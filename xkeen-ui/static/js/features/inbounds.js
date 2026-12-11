import { setDisclosureDisplay } from 'xk-core/js/pages/screen_motion.js';
import { loadBackupsFeatureApi } from 'xk-core/js/features/backup_actions_loader.js';
import { getRestartLogApi } from 'xk-core/js/features/restart_log.js';
import {
  getXkeenFilePath,
  getXkeenUiConfigShellApi,
  openXkeenJsonEditor,
  syncXkeenBodyScrollLock,
  toastXkeen,
} from 'xk-core/js/features/xkeen_runtime.js';

let inboundsModuleApi = null;

(() => {
  // Inbounds mode selector for 03_inbounds.json
  // API:
  //  - GET  /api/inbounds  -> { mode: "mixed"|"tproxy"|"redirect"|"custom"|null }
  //  - POST /api/inbounds  -> { ok:true, mode:"...", restarted?:bool }
  //
  // This module owns:
  //  - wiring of UI buttons + collapse state
  //  - load/save calls
  //  - backup button call (/api/backup-inbounds)
  //
  // It is designed to coexist with legacy main.js:
  // main.js will prefer this module when present.

  inboundsModuleApi = (() => {
    let inited = false;
    // last mode that is known to be applied on backend (from load/save)
    let currentMode = null;
    // last loaded config snapshot (for extras detection)
    let lastConfig = null;
    let lastExtrasTags = [];
    let lastSocksPort = null;
    // guard against double-fire when clicking labels / rapid toggles
    let autoSaveInFlight = false;

    // Apply modal state
    let _applyModalBound = false;
    let _applyModalResolver = null;
    let _applyModalEscHandler = null;
    let _applyModalCtx = null;

    // Active inbounds fragment file (basename or absolute). Controlled by dropdown.
    let _activeFragment = null;
    let _fragmentItems = [];
    let _fragmentDir = '';
    let _featureLifecycle = null;

    const IDS = {
      fragmentSelect: 'inbounds-fragment-select',
      fragmentRefresh: 'inbounds-fragment-refresh-btn',
      fileCode: 'inbounds-file-code',
    };

    function $(id) {
      return document.getElementById(id);
    }

    function setInboundsStatus(statusEl, message, tone, options) {
      if (!statusEl) return;
      const kind = String(tone || 'info').trim().toLowerCase();
      const state = kind === 'success' ? 'ok' : (kind === 'loading' ? 'loading' : (kind === 'warning' || kind === 'error' ? kind : ''));
      try { statusEl.textContent = String(message || ''); } catch (e) {}
      try {
        const details = options && options.details ? String(options.details).trim() : '';
        if (details) {
          const detailId = 'inbounds-status-detail-text';
          const button = document.createElement('button');
          button.type = 'button';
          button.className = 'xk-inbounds-status-details-btn';
          button.textContent = 'Подробнее';
          button.setAttribute('aria-expanded', 'false');
          button.setAttribute('aria-controls', detailId);
          button.setAttribute('data-tooltip', details);

          const detail = document.createElement('span');
          detail.id = detailId;
          detail.className = 'xk-inbounds-status-details-text';
          detail.textContent = details;
          detail.hidden = true;

          button.addEventListener('click', () => {
            const expanded = button.getAttribute('aria-expanded') === 'true';
            button.setAttribute('aria-expanded', expanded ? 'false' : 'true');
            button.textContent = expanded ? 'Подробнее' : 'Скрыть';
            detail.hidden = expanded;
          });

          statusEl.appendChild(document.createTextNode(' '));
          statusEl.appendChild(button);
          statusEl.appendChild(detail);
        }
      } catch (e1) {}
      try {
        statusEl.classList.toggle('success', kind === 'success');
        statusEl.classList.toggle('warning', kind === 'warning');
        statusEl.classList.toggle('error', kind === 'error');
        if (state) statusEl.dataset.state = state;
        else delete statusEl.dataset.state;
        statusEl.setAttribute('aria-busy', kind === 'loading' ? 'true' : 'false');
      } catch (e2) {}
    }

    function formatSaveError(data, status) {
      const payload = data && typeof data === 'object' ? data : {};
      const code = String(payload.code || payload.error || '').trim();
      const detail = String(payload.error || '').trim();
      const hint = String(payload.hint || '').trim();
      if (code === 'port_conflict') {
        const conflict = payload.conflict && typeof payload.conflict === 'object' ? payload.conflict : {};
        const port = Number(conflict.port);
        const overlap = Array.isArray(conflict.overlap)
          ? conflict.overlap.map((item) => String(item || '').toUpperCase()).filter(Boolean).join('/')
          : '';
        const socketLabel = Number.isFinite(port) && port > 0
          ? (String(Math.trunc(port)) + (overlap ? ('/' + overlap) : ''))
          : '';
        const message = socketLabel
          ? ('Не удалось сохранить: конфликт порта ' + socketLabel + '.')
          : 'Не удалось сохранить: конфликт порта.';
        return {
          message,
          details: [detail, hint].filter(Boolean).join(' '),
        };
      }
      return {
        message: 'Save error: ' + (detail || status),
        details: hint,
      };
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
        _featureLifecycle = factory.call(shell, 'inbounds', {
          label: 'Inbounds',
          fileCodeId: IDS.fileCode,
          dirtySourceName: 'mode',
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
        return lifecycle.publish(patch || {}, reason || 'inbounds-state');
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
          label: 'Inbounds',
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
      const lifecycle = getFeatureLifecycle();
      if (!lifecycle || typeof lifecycle.guardSwitch !== 'function') return false;
      return lifecycle.guardSwitch(Object.assign({
        currentValue: String(prev || ''),
        nextValue: String(next || ''),
        title: 'Несохранённые изменения',
        message: 'Во вкладке inbounds есть несохранённые изменения. Переключить файл и потерять их?',
        okText: 'Переключить',
        cancelText: 'Остаться',
      }, (opts && typeof opts === 'object') ? opts : {}));
    }

    function getSelectedMode() {
      try {
        const selected = document.querySelector('input[name="inbounds_mode"]:checked');
        return selected ? String(selected.value || '') : '';
      } catch (e) {}
      return '';
    }

    function getModeLabel(mode) {
      const value = String(mode || '').trim();
      return value === 'mixed' ? 'Hybrid' : value;
    }

    function syncDirtyUi(dirty) {
      try {
        const saveBtn = $('inbounds-save-btn');
        if (saveBtn) saveBtn.classList.toggle('dirty', !!dirty);
      } catch (e) {}
    }

    function syncDirtyState(forceDirty) {
      const currentValue = String(getSelectedMode() || '');
      const savedValue = String(currentMode || '');
      const dirty = (typeof forceDirty === 'boolean')
        ? !!forceDirty
        : (currentValue !== savedValue);

      syncDirtyUi(dirty);

      const dirtyOpts = {
        sourceName: 'mode',
        scopeLabel: 'Inbounds',
        confirmTitle: 'Несохранённые изменения',
        confirmMessage: 'Во вкладке inbounds есть несохранённые изменения. Переключить файл и потерять их?',
        okText: 'Переключить',
        cancelText: 'Остаться',
        label: 'Режим inbounds',
        summary: dirty ? 'Выбран новый режим, но он ещё не сохранён.' : '',
        currentValue,
        savedValue,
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
        if (name) localStorage.setItem('xkeen.inbounds.fragment', String(name));
      } catch (e) {}
    }

    function restoreRememberedFragment() {
      try {
        const v = localStorage.getItem('xkeen.inbounds.fragment');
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

    async function refreshFragmentsList(opts) {
      const sel = $(IDS.fragmentSelect);
      if (!sel) return;

      const notify = !!(opts && opts.notify);

      let data = null;
      try {
        const res = await fetch('/api/inbounds/fragments', { cache: 'no-store' });
        data = await res.json().catch(() => null);
      } catch (e) {
        data = null;
      }

      if (!data || !data.ok || !Array.isArray(data.items)) {
        try { if (notify) toastXkeen('Не удалось обновить список inbounds', 'error'); } catch (e) {}
        return;
      }

      const currentDefault = (data.current || sel.dataset.current || '').toString();
      const remembered = restoreRememberedFragment();
      const preferred = (getActiveFragment() || remembered || currentDefault || (data.items[0] ? data.items[0].name : '')).toString();

      try { if (sel.dataset) sel.dataset.dir = String(data.dir || ''); } catch (e) {}
      sel.innerHTML = '';

      const names = data.items.map((it) => String(it.name || '')).filter(Boolean);
      if (currentDefault && names.indexOf(currentDefault) === -1) {
        const opt = document.createElement('option');
        opt.value = currentDefault;
        opt.textContent = decorateFragmentName(currentDefault) + ' (текущий)';
        sel.appendChild(opt);
      }

      data.items.forEach((it) => {
        const name = String(it.name || '');
        if (!name) return;
        const opt = document.createElement('option');
        opt.value = name;
        opt.textContent = decorateFragmentName(name);
        sel.appendChild(opt);
      });

      try {
        const finalChoice = names.indexOf(preferred) !== -1 ? preferred : (currentDefault || (names[0] || ''));
        if (finalChoice) sel.value = finalChoice;
        const dir = data.dir ? String(data.dir).replace(/\/+$/, '') : '';
        applyActiveFragment(sel.value || finalChoice || null, dir, data.items);
      } catch (e) {}

      // Wire refresh button (once)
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
      try { if (notify) toastXkeen('Список inbounds обновлён', 'success'); } catch (e) {}

      // Wire select change (once)
      try {
        if (!sel.dataset.xkWired) {
          sel.addEventListener('change', async (e) => {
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
        // allow clicking on buttons inside header without toggling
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

    function applyCollapseState(open, animate = false) {
      const header = $('inbounds-header');
      const body = $('inbounds-body');
      const arrow = $('inbounds-arrow');
      if (!body || !arrow) return;

      const expanded = !!open;
      setDisclosureDisplay(body, header, expanded, { animate });
      try {
        if (header) {
          header.setAttribute('aria-expanded', expanded ? 'true' : 'false');
          if (header.dataset) header.dataset.xkCollapseOpen = expanded ? '1' : '0';
        }
      } catch (e) {}
    }

    function setCollapsedFromStorage() {
      const body = $('inbounds-body');
      const arrow = $('inbounds-arrow');
      if (!body || !arrow) return;

      let open = false;
      try {
        if (window.localStorage) {
          const stored = localStorage.getItem('xkeen_inbounds_open');
          if (stored === '1') open = true;
          else if (stored === '0') open = false;
        }
      } catch (e) {
        // ignore
      }

      applyCollapseState(open);
    }

    function toggleCard() {
      const body = $('inbounds-body');
      const arrow = $('inbounds-arrow');
      if (!body || !arrow) return;

      const willOpen = body.style.display === 'none';
      applyCollapseState(willOpen, true);

      try {
        if (window.localStorage) {
          localStorage.setItem('xkeen_inbounds_open', willOpen ? '1' : '0');
        }
      } catch (e) {
        // ignore
      }
    }

    function analyzeConfig(cfg) {
      const extras = [];
      let socksPort = null;
      try {
        const inb = Array.isArray(cfg) ? cfg : (cfg && cfg.inbounds);
        if (Array.isArray(inb)) {
          inb.forEach((it) => {
            if (!it || typeof it !== 'object') return;
            const tag = (typeof it.tag === 'string') ? it.tag.trim() : '';
            if (tag === 'redirect' || tag === 'tproxy') return;
            if (tag) extras.push(tag);
            else extras.push('(без тега)');
            if (tag === 'socks-in') {
              const p = Number(it.port);
              if (Number.isFinite(p) && p > 0) socksPort = Math.trunc(p);
            }
          });
        }
      } catch (e) {}

      // de-dup extras for nicer UI
      const seen = new Set();
      const uniq = [];
      extras.forEach((t) => {
        const k = String(t || '');
        if (!k || seen.has(k)) return;
        seen.add(k);
        uniq.push(k);
      });
      return { extrasTags: uniq, socksPort };
    }

    function _extractInbounds(cfg) {
      try {
        if (Array.isArray(cfg)) return cfg;
        if (cfg && typeof cfg === 'object' && Array.isArray(cfg.inbounds)) return cfg.inbounds;
      } catch (e) {}
      return [];
    }

    function _portSpecContains(spec, port) {
      try {
        const p = Number(port);
        if (!Number.isFinite(p)) return false;

        if (typeof spec === 'number') {
          const n = Math.trunc(spec);
          return n === Math.trunc(p);
        }

        if (typeof spec === 'string') {
          const s = spec.trim();
          if (!s) return false;

          // Fast path: pure number
          if (/^\d+$/.test(s)) return Math.trunc(p) == parseInt(s, 10);

          // Comma-separated list, allow ranges like 1000-2000 or 1000:2000
          const parts = s.split(',').map(x => x.trim()).filter(Boolean);
          for (const part of parts) {
            if (!part) continue;
            // Range
            const m = part.match(/^(\d+)\s*[-:]\s*(\d+)$/);
            if (m) {
              const a = parseInt(m[1], 10);
              const b = parseInt(m[2], 10);
              if (Number.isFinite(a) && Number.isFinite(b)) {
                const lo = Math.min(a, b);
                const hi = Math.max(a, b);
                if (Math.trunc(p) >= lo && Math.trunc(p) <= hi) return true;
              }
              continue;
            }
            if (/^\d+$/.test(part)) {
              const n = parseInt(part, 10);
              if (Math.trunc(p) === n) return true;
            }
          }
        }
      } catch (e) {}
      return false;
    }

    function findPortConflicts(cfg, port, preserveExtras) {
      const conflicts = [];
      const inb = _extractInbounds(cfg);
      if (!Array.isArray(inb) || !inb.length) return conflicts;

      inb.forEach((it) => {
        try {
          if (!it || typeof it !== 'object') return;
          const tag = (typeof it.tag === 'string') ? it.tag.trim() : '';
          // We'll replace socks-in if user enables it, so don't treat it as a conflict.
          if (tag === 'socks-in') return;

          // If user disables preserving extras, check only system tags.
          if (!preserveExtras && tag !== 'redirect' && tag !== 'tproxy') return;

          const spec = it.port;
          if (_portSpecContains(spec, port)) {
            const t = tag ? tag : '(без тега)';
            conflicts.push(t + (spec != null ? ' (port=' + String(spec) + ')' : ''));
          }
        } catch (e) {}
      });

      // de-dup for nicer UI
      const seen = new Set();
      const uniq = [];
      conflicts.forEach((x) => {
        const k = String(x || '');
        if (!k || seen.has(k)) return;
        seen.add(k);
        uniq.push(k);
      });
      return uniq;
    }

    function formatExtrasShort(tags) {
      try {
        const arr = Array.isArray(tags) ? tags.filter(Boolean) : [];
        if (!arr.length) return '';
        const head = arr.slice(0, 3).join(', ');
        if (arr.length <= 3) return head;
        return head + ` и ещё ${arr.length - 3}`;
      } catch (e) {
        return '';
      }
    }

    function shouldShowApplyModal() {
      return currentMode === 'custom' || (Array.isArray(lastExtrasTags) && lastExtrasTags.length > 0);
    }

    function setModeRadio(mode) {
      const radios = document.querySelectorAll('input[name="inbounds_mode"]');
      if (!radios || !radios.length) return;
      radios.forEach((r) => {
        try {
          if (!mode || (mode !== 'mixed' && mode !== 'tproxy' && mode !== 'redirect')) {
            r.checked = false;
          } else {
            r.checked = (r.value === mode);
          }
        } catch (e) {}
      });
    }

    function getApplyModalEls() {
      return {
        modal: $('inbounds-apply-modal'),
        closeBtn: $('inbounds-apply-close-btn'),
        cancelBtn: $('inbounds-apply-cancel-btn'),
        okBtn: $('inbounds-apply-ok-btn'),
        desc: $('inbounds-apply-desc'),
        preserve: $('inbounds-apply-preserve-extras'),
        extrasHint: $('inbounds-apply-extras-hint'),
        addSocks: $('inbounds-apply-add-socks'),
        socksRow: $('inbounds-apply-socks-row'),
        socksPort: $('inbounds-apply-socks-port'),
        warn: $('inbounds-apply-warn'),
        error: $('inbounds-apply-error'),
      };
    }

    function showApplyModal(ctx) {
      const ui = getApplyModalEls();
      if (!ui.modal || !ui.okBtn || !ui.cancelBtn || !ui.closeBtn || !ui.preserve || !ui.addSocks || !ui.socksPort) {
        return Promise.resolve({ preserveExtras: true, addSocks: false, socksPort: null });
      }

      // Close any previous unresolved modal.
      if (typeof _applyModalResolver === 'function') {
        try { _applyModalResolver(null); } catch (e) {}
        _applyModalResolver = null;
      }
      _applyModalCtx = ctx || {};

      // Bind handlers once.
      if (!_applyModalBound) {
        _applyModalBound = true;

        function hideWith(val) {
          const ui2 = getApplyModalEls();
          try { if (ui2.error) { ui2.error.style.display = 'none'; ui2.error.textContent = ''; } } catch (e0) {}
          try { if (ui2.warn) { ui2.warn.style.display = 'none'; ui2.warn.textContent = ''; } } catch (e0w) {}
          try { ui2.modal.classList.add('hidden'); } catch (e1) {}
          try { syncXkeenBodyScrollLock(false); } catch (e2) {}

          if (_applyModalEscHandler) {
            try { document.removeEventListener('keydown', _applyModalEscHandler); } catch (e4) {}
          }

          const r = _applyModalResolver;
          _applyModalResolver = null;
          if (typeof r === 'function') {
            try { r(val); } catch (e5) {}
          }
        }

        function refreshWarn() {
          const ui2 = getApplyModalEls();
          try { if (ui2.warn) { ui2.warn.style.display = 'none'; ui2.warn.textContent = ''; } } catch (e0) {}
          try {
            if (!ui2.warn || !ui2.addSocks || !ui2.addSocks.checked) return;
            const raw = Number(ui2.socksPort.value || ui2.socksPort.placeholder || 1080);
            const p2 = Math.trunc(raw);
            if (!Number.isFinite(p2) || p2 < 1 || p2 > 65535) return;
            const preserveExtras = !!(ui2.preserve && ui2.preserve.checked);
            const cfg = (_applyModalCtx && _applyModalCtx.config) ? _applyModalCtx.config : lastConfig;
            const hits = findPortConflicts(cfg, p2, preserveExtras);
            if (hits && hits.length) {
              ui2.warn.textContent = '⚠️ Порт ' + p2 + ' уже используется: ' + hits.join(', ') + '. Выберите другой порт, иначе Xray может не запуститься.';
              ui2.warn.style.display = 'block';
            }
          } catch (e1) {}
        }

        // Backdrop click closes.
        ui.modal.addEventListener('click', (e) => {
          if (e.target === ui.modal) hideWith(null);
        });
        ui.closeBtn.addEventListener('click', (e) => { e.preventDefault(); hideWith(null); });
        ui.cancelBtn.addEventListener('click', (e) => { e.preventDefault(); hideWith(null); });

        ui.addSocks.addEventListener('change', () => {
          const ui2 = getApplyModalEls();
          const on = !!ui2.addSocks.checked;
          try { ui2.socksRow.style.display = on ? 'block' : 'none'; } catch (e) {}
          try { refreshWarn(); } catch (e) {}
        });

        try {
          ui.preserve.addEventListener('change', () => {
            try { refreshWarn(); } catch (e) {}
          });
        } catch (e) {}

        try {
          ui.socksPort.addEventListener('input', () => {
            try { refreshWarn(); } catch (e) {}
          });
          ui.socksPort.addEventListener('change', () => {
            try { refreshWarn(); } catch (e) {}
          });
        } catch (e) {}

        ui.okBtn.addEventListener('click', (e) => {
          e.preventDefault();
          const ui2 = getApplyModalEls();
          const preserveExtras = !!ui2.preserve.checked;
          const addSocks = !!ui2.addSocks.checked;
          let socksPort = null;

          try { if (ui2.error) { ui2.error.style.display = 'none'; ui2.error.textContent = ''; } } catch (e0) {}

          if (addSocks) {
            const p = Number(ui2.socksPort.value || ui2.socksPort.placeholder || 1080);
            const p2 = Math.trunc(p);
            if (!Number.isFinite(p2) || p2 < 1 || p2 > 65535) {
              try {
                if (ui2.error) {
                  ui2.error.textContent = 'Некорректный порт. Укажите число 1…65535.';
                  ui2.error.style.display = 'block';
                }
                ui2.socksPort.focus();
              } catch (e1) {}
              return;
            }
            socksPort = p2;
          }

          hideWith({ preserveExtras, addSocks, socksPort });
        });

        // ESC closes.
        _applyModalEscHandler = (e) => {
          if (e && (e.key === 'Escape' || e.key === 'Esc')) {
            hideWith(null);
          }
        };
      }

      // Populate UI
      const extrasShort = formatExtrasShort(_applyModalCtx.extrasTags || []);
      try {
        if (ui.desc) {
          const m = String(_applyModalCtx.selectedMode || '');
          ui.desc.textContent = `Применение пресета режима: ${m}.`;
        }
      } catch (e) {}
      try {
        if (ui.extrasHint) {
          if (extrasShort) {
            ui.extrasHint.textContent = 'Обнаружены пользовательские секции: ' + extrasShort + '.';
          } else {
            ui.extrasHint.textContent = 'Пользовательские секции не обнаружены.';
          }
        }
      } catch (e) {}

      try { ui.preserve.checked = true; } catch (e) {}
      try { ui.addSocks.checked = false; } catch (e) {}
      try { ui.socksRow.style.display = 'none'; } catch (e) {}
      try {
        const p = Number(_applyModalCtx.socksPort) || 1080;
        ui.socksPort.value = String(Math.trunc(p));
      } catch (e) {}
      try { if (ui.warn) { ui.warn.style.display = 'none'; ui.warn.textContent = ''; } } catch (e) {}
      try { if (ui.error) { ui.error.style.display = 'none'; ui.error.textContent = ''; } } catch (e) {}

      // Show modal
      try { ui.modal.classList.remove('hidden'); } catch (e) {}
      try { syncXkeenBodyScrollLock(true); } catch (e2) {}

      // Attach ESC handler (created in one-time binding above).
      try { if (_applyModalEscHandler) document.removeEventListener('keydown', _applyModalEscHandler); } catch (e) {}
      try { if (_applyModalEscHandler) document.addEventListener('keydown', _applyModalEscHandler); } catch (e) {}

      setTimeout(() => {
        try { ui.cancelBtn.focus(); } catch (e) {}
      }, 0);

      return new Promise((resolve) => {
        _applyModalResolver = resolve;
      });
    }

    async function load(opts) {
      const statusEl = $('inbounds-status');
      const silent = !!(opts && opts.silent);
      publishLifecycleState({ loading: true, initialized: false }, 'inbounds-load-start');
      try {
        const file = getActiveFragment();
        const url = file ? ('/api/inbounds?file=' + encodeURIComponent(file)) : '/api/inbounds';
        const res = await fetch(url, { cache: 'no-store' });
        if (!res.ok) {
          if (statusEl && !silent) setInboundsStatus(statusEl, 'Не удалось загрузить inbounds.', 'error');
          return;
        }
        const data = await res.json().catch(() => ({}));
        const mode = data && data.mode;

        lastConfig = (data && data.config) ? data.config : null;
        const a = analyzeConfig(lastConfig);
        lastExtrasTags = a.extrasTags || [];
        lastSocksPort = a.socksPort;

        // remember current applied mode
        currentMode = mode || null;

        if (mode === 'mixed' || mode === 'tproxy' || mode === 'redirect') {
          const radio = document.querySelector('input[name="inbounds_mode"][value="' + mode + '"]');
          if (radio) radio.checked = true;
        }
        try { syncDirtyState(false); } catch (e) {}
        publishLifecycleState({
          savedValue: String(currentMode || ''),
          currentValue: String(getSelectedMode() || currentMode || ''),
          initialized: true,
        }, 'inbounds-load-success');

        if (statusEl && !silent) {
          const extrasShort = formatExtrasShort(lastExtrasTags);
          if (mode === 'custom') {
            setInboundsStatus(statusEl, extrasShort
              ? ('Обнаружен пользовательский конфиг (не совпадает с пресетами). Пользовательские секции: ' + extrasShort + '.')
              : 'Обнаружен пользовательский конфиг (не совпадает с пресетами).', 'warning');
          } else if (mode) {
            setInboundsStatus(statusEl, extrasShort
              ? ('Текущий режим: ' + getModeLabel(mode) + '. Есть пользовательские секции: ' + extrasShort + '.')
              : ('Текущий режим: ' + getModeLabel(mode)), extrasShort ? 'warning' : 'info');
          } else {
            setInboundsStatus(statusEl, 'Режим не определён (файл отсутствует или повреждён).', 'warning');
          }
        }

        try {
          if (typeof updateLastActivity === 'function') {
            const fp = getXkeenFilePath('inbounds', '');
            updateLastActivity('loaded', 'inbounds', fp);
          }
        } catch (e) {}
      } catch (e) {
        console.error(e);
        if (statusEl && !silent) setInboundsStatus(statusEl, 'Ошибка загрузки inbounds.', 'error');
      } finally {
        publishLifecycleState({ loading: false, initialized: true }, 'inbounds-load-finished');
      }
    }

    function wireModeAutosave() {
      const radios = document.querySelectorAll('input[name="inbounds_mode"]');
      if (!radios || !radios.length) return;

      radios.forEach((r) => {
        if (r.dataset && r.dataset.xkeenWiredMode === '1') return;
        r.addEventListener('change', async () => {
          const statusEl = $('inbounds-status');
          const toggle = $('inbounds-autorestart');
          const restart = toggle ? !!toggle.checked : false;

          // If autorestart is enabled: apply immediately on mode change.
          if (restart) {
            // avoid redundant restarts when user clicks the already active mode
            if (currentMode === r.value && !autoSaveInFlight) {
              if (statusEl) setInboundsStatus(statusEl, 'Текущий режим: ' + getModeLabel(currentMode), 'info');
              try { syncDirtyState(false); } catch (e) {}
              return;
            }
            if (autoSaveInFlight) return;
            try { syncDirtyState(); } catch (e) {}
            autoSaveInFlight = true;
            try {
              await save();
            } finally {
              autoSaveInFlight = false;
            }
            return;
          }

          // If autorestart is disabled: only mark selection as pending.
          if (statusEl) {
            setInboundsStatus(statusEl, 'Выбрано: ' + getModeLabel(r.value) + '. Нажмите «Сохранить» чтобы применить.', 'warning');
          }
          try { syncDirtyState(); } catch (e) {}
        });

        if (r.dataset) r.dataset.xkeenWiredMode = '1';
      });
    }

    async function save() {
      const statusEl = $('inbounds-status');
      const selected = document.querySelector('input[name="inbounds_mode"]:checked');
      const toggle = $('inbounds-autorestart');
      publishLifecycleState({ saving: true, initialized: true }, 'inbounds-save-start');
      let streamedRestart = false;
      try {
        if (!selected) {
          if (statusEl) setInboundsStatus(statusEl, 'Выбери режим перед сохранением.', 'warning');
          return;
        }

        const mode = selected.value;
        const restart = toggle ? !!toggle.checked : false;

        // When config is custom or contains extras, ask how to apply preset.
        let preserve_extras = true;
        let add_socks = false;
        let socks_port = null;
        const isPresetMode = (mode === 'mixed' || mode === 'tproxy' || mode === 'redirect');
        if (isPresetMode && shouldShowApplyModal()) {
          const opts = await showApplyModal({
            selectedMode: mode,
            extrasTags: lastExtrasTags,
            socksPort: lastSocksPort,
            config: lastConfig,
          });
          if (!opts) {
            if (statusEl) setInboundsStatus(statusEl, 'Отменено.', 'info');
            // Revert selection to the last known backend mode when user cancels.
            setModeRadio(currentMode);
            try { syncDirtyState(false); } catch (e) {}
            return;
          }
          preserve_extras = !!opts.preserveExtras;
          add_socks = !!opts.addSocks;
          socks_port = opts.socksPort != null ? Number(opts.socksPort) : null;
        }

        try {
          const file = getActiveFragment();
          const params = new URLSearchParams();
          if (file) params.set('file', file);
          if (restart) params.set('async', '1');
          const url = '/api/inbounds' + (params.toString() ? ('?' + params.toString()) : '');
          const res = await fetch(url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ mode, restart, preserve_extras, add_socks, socks_port }),
          });
          const data = await res.json().catch(() => ({}));

          if (res.ok && data && data.ok) {
            let msg = 'Режим сохранён: ' + (data.mode || mode) + '.';
            if (statusEl) setInboundsStatus(statusEl, msg, 'success');

            // keep currentMode in sync
            currentMode = (data && data.mode) ? data.mode : mode;
            try { syncDirtyState(false); } catch (e) {}
            publishLifecycleState({
              savedValue: String(currentMode || ''),
              currentValue: String(getSelectedMode() || currentMode || ''),
            }, 'inbounds-save-success');
            // Refresh extras snapshot silently (so next apply doesn't show modal unnecessarily).
            try { await load({ silent: true }); } catch (e) {}
            try {
              if (typeof updateLastActivity === 'function') {
                const fp = getXkeenFilePath('inbounds', '');
                updateLastActivity('saved', 'inbounds', fp);
              }
            } catch (e) {}

            const jobId = (data && (data.restart_job_id || data.job_id || data.restartJobId))
              ? String(data.restart_job_id || data.job_id || data.restartJobId)
              : '';

            if (restart && jobId) {
              streamedRestart = true;
              if (statusEl) setInboundsStatus(statusEl, 'Режим сохранён. Перезапуск xkeen...', 'loading');
              const result = await streamRestartJob(jobId, 'xkeen -restart (job)...\n');
              const ok = !!(result && result.ok);
              if (ok) {
                msg = 'Режим сохранён: ' + (data.mode || mode) + '. xkeen перезапущен.';
                if (statusEl) setInboundsStatus(statusEl, msg, 'success');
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
                msg = 'Режим сохранён, но перезапуск xkeen завершился с ошибкой.';
                if (statusEl) setInboundsStatus(statusEl, msg, 'warning');
                try { toastXkeen(msg, 'error'); } catch (e2) {}
              }
            } else {
              try { if (!data || !data.restarted) { if (typeof showToast === 'function') showToast(msg, false); } } catch (e) {}
            }
          } else {
            const errorView = formatSaveError(data, res.status);
            if (statusEl) setInboundsStatus(statusEl, errorView.message, 'error', { details: errorView.details });
            try { if (typeof showToast === 'function') showToast(errorView.message, true); } catch (e) {}
          }
        } catch (e) {
          console.error(e);
          const msg = 'Ошибка сохранения режима inbounds.';
          if (statusEl) setInboundsStatus(statusEl, msg, 'error');
          try { if (typeof showToast === 'function') showToast(msg, true); } catch (e2) {}
        } finally {
          if (!streamedRestart) {
            try { refreshRestartLog(); } catch (e) {}
          }
        }
      } finally {
        publishLifecycleState({ saving: false, initialized: true }, 'inbounds-save-finished');
      }
    }

    async function backup() {
      const statusEl = $('inbounds-status');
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

      const fileLabel = _baseName(getXkeenFilePath('inbounds', ''), '03_inbounds.json');

      try {
        const file = getActiveFragment();
        const url = file ? ('/api/backup-inbounds?file=' + encodeURIComponent(file)) : '/api/backup-inbounds';
        const res = await fetch(url, { method: 'POST' });
        const data = await res.json().catch(() => ({}));

        if (res.ok && data && data.ok) {
          const msg = 'Бэкап ' + fileLabel + ' создан: ' + (data.filename || '');
          if (statusEl) setInboundsStatus(statusEl, msg, 'success');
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
          if (statusEl) setInboundsStatus(statusEl, msg, 'error');
          try { if (typeof showToast === 'function') showToast(msg, true); } catch (e) {}
        }
      } catch (e) {
        console.error(e);
        const msg = 'Ошибка создания бэкапа ' + fileLabel + '.';
        if (statusEl) setInboundsStatus(statusEl, msg, 'error');
        try { if (typeof showToast === 'function') showToast(msg, true); } catch (e2) {}
      }
    }

    function init() {
      const hasAny =
        $('inbounds-body') ||
        $('inbounds-save-btn') ||
        document.querySelector('input[name="inbounds_mode"]');

      if (!hasAny) return;
      if (inited) return;
      inited = true;

      try { syncShellState(_fragmentDir, _fragmentItems); } catch (e) {}
      try {
        publishLifecycleState({
          currentValue: String(getSelectedMode() || ''),
          savedValue: String(currentMode || ''),
          initialized: false,
          loading: false,
          saving: false,
        }, 'inbounds-init');
      } catch (e) {}

      setCollapsedFromStorage();
      wireHeader('inbounds-header', toggleCard);

      // Fragment selector
      refreshFragmentsList();

      // Buttons
      bindConfigAction('inbounds-save-btn', save);
      bindConfigAction('inbounds-backup-btn', backup, { kind: 'backup' });
      bindConfigAction('inbounds-restore-auto-btn', () => {
        loadBackupsFeatureApi().then((backupsApi) => {
          try {
            if (backupsApi && typeof backupsApi.restoreAuto === 'function') {
              backupsApi.restoreAuto('inbounds', { confirmed: true });
            } else {
              if (typeof showToast === 'function') showToast('Модуль бэкапов не загружен.', true);
            }
          } catch (e) {}
        });
      }, { kind: 'restoreAuto' });
      bindConfigAction('inbounds-open-editor-btn', () => {
        try {
          if (openXkeenJsonEditor('inbounds') != null) {
            return;
          } else {
            if (typeof showToast === 'function') showToast('Модуль JSON-редактора не загружен.', true);
          }
        } catch (e) {}
      }, { kind: 'openEditor' });

      // Initial load
      load();

      // Autosave on radio change when "autorestart" is enabled
      wireModeAutosave();
    }

    return {
      init,
      load,
      save,
      backup,
      toggleCard,
    };
  })();
})();
export function getInboundsApi() {
  try {
    if (inboundsModuleApi && typeof inboundsModuleApi.init === 'function') return inboundsModuleApi;
  } catch (error) {
    return null;
  }
  return null;
}

function callInboundsApi(method, ...args) {
  const api = getInboundsApi();
  if (!api || typeof api[method] !== 'function') return null;
  return api[method](...args);
}

export function initInbounds(...args) {
  return callInboundsApi('init', ...args);
}

export function loadInbounds(...args) {
  return callInboundsApi('load', ...args);
}

export function saveInbounds(...args) {
  return callInboundsApi('save', ...args);
}

export function backupInbounds(...args) {
  return callInboundsApi('backup', ...args);
}

export function toggleInboundsCard(...args) {
  return callInboundsApi('toggleCard', ...args);
}

export const inboundsApi = Object.freeze({
  get: getInboundsApi,
  init: initInbounds,
  load: loadInbounds,
  save: saveInbounds,
  backup: backupInbounds,
  toggleCard: toggleInboundsCard,
});
