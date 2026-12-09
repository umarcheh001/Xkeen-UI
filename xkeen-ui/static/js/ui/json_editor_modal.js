import { getRestartLogApi } from '../features/restart_log.js';
import { loadModulePart } from '../features/module_parts.js';
import { MOBILE_LAYOUT_QUERY } from './responsive.js';
import {
  attachXkeenEditorToolbar,
  getXkeenDiffApi,
  getXkeenEditorActionsApi,
  getXkeenEditorToolbarMiniItems,
  getXkeenFilePath,
  getXkeenPageFilesConfig,
} from '../features/xkeen_runtime.js';
import {
  applySchemaToEditor,
  clearSchemaFromEditor,
  resolveEditorSnippetProvider,
} from './editor_schema.js';

(() => {
  // JSON editor modal for 03_inbounds.json / 04_outbounds.json
  // Public API:
  //   XKeen.jsonEditor.open('inbounds'|'outbounds')
  //   XKeen.jsonEditor.close()
  //   XKeen.jsonEditor.save()
  //   XKeen.jsonEditor.init()  (optional)

  window.XKeen = window.XKeen || {};
  const XKeen = window.XKeen;
  XKeen.state = XKeen.state || {};
  XKeen.ui = XKeen.ui || {};
  XKeen.jsonEditor = XKeen.jsonEditor || {};

  let _inited = false;
  let _cm = null;
  let _cmFacade = null;
  let _monaco = null;
  let _monacoFacade = null;
  let _kind = 'codemirror';
  let _engineUnsub = null;
  let _settingsUnsub = null;
  let _dirtyUnsub = null;
  let _currentTarget = null;
  let _savedText = '';
  let _viewStateStore = null;
  let _modalResizeWired = false;
  let _diffScopeRegistered = false;
  const mobileLayout = window.matchMedia(MOBILE_LAYOUT_QUERY);

  function el(id) {
    return document.getElementById(id);
  }

  function placeToolbar() {
    const modal = el('json-editor-modal');
    const toolbar = el('json-editor-toolbar');
    const editorToolbar = _cm?._xkeenToolbarEl;
    if (mobileLayout.matches) {
      modal.querySelector('.xk-modal-header-actions').prepend(toolbar);
    } else {
      modal.querySelector('.modal-body').insertBefore(toolbar, el('json-editor-file-label').nextSibling);
    }
    if (editorToolbar) toolbar.after(editorToolbar);
  }

  function getModalApi() {
    try {
      if (window.XKeen && XKeen.ui && XKeen.ui.modal) return XKeen.ui.modal;
    } catch (e) {}
    return null;
  }

  function getConfigDirtyApi() {
    try {
      if (window.XKeen && XKeen.ui && XKeen.ui.configDirty) return XKeen.ui.configDirty;
    } catch (e) {}
    return null;
  }


  function getUiSettingsApi() {
    try {
      if (window.XKeen && XKeen.ui && XKeen.ui.settings) return XKeen.ui.settings;
    } catch (e) {}
    return null;
  }

  async function _diffReloadActiveJsonFile() {
    const target = _currentTarget;
    if (!target) throw new Error('json-editor: no active target');
    const baseUrl = target === 'inbounds' ? '/api/inbounds' : '/api/outbounds';
    const url = buildTargetUrl(target, baseUrl);
    const res = await fetch(url, { cache: 'no-store' });
    if (!res.ok) throw new Error('json-editor reload: HTTP ' + res.status);
    return String(await res.text());
  }

  async function _diffListJsonEditorSnapshots() {
    try {
      const res = await fetch('/api/xray/snapshots', { cache: 'no-store' });
      if (!res.ok) return [];
      const items = await res.json();
      if (!Array.isArray(items)) return [];

      const activeBase = _currentTarget ? activeFileParam(_currentTarget) : '';
      const out = [];
      items.forEach((it) => {
        if (!it || typeof it !== 'object') return;
        const name = String(it.name || '').trim();
        if (!name) return;
        if (activeBase && name !== activeBase) return;
        out.push({
          id: name,
          label: name + (it.mtime ? ' · ' + it.mtime : ''),
          createdAt: String(it.mtime || ''),
        });
      });
      return out;
    } catch (e) {
      return [];
    }
  }

  async function _diffReadJsonEditorSnapshot(snapId) {
    const name = String(snapId || '').trim();
    if (!name) throw new Error('json-editor snapshot: missing name');
    const url = '/api/xray/snapshots/read?name=' + encodeURIComponent(name);
    const res = await fetch(url, { cache: 'no-store' });
    let payload = null;
    try { payload = await res.json(); } catch (e) {}
    if (!res.ok || !payload || payload.ok === false) {
      const err = (payload && payload.error) || ('json-editor snapshot: HTTP ' + res.status);
      throw new Error(err);
    }
    return String(payload.text || '');
  }

  // The diff viewer is loaded on its first use, after this code has
  // started, so the scope is registered when the viewer announces itself.
  document.addEventListener('xkeen:diff-engine-ready', () => {
    try { ensureJsonEditorDiffScopeRegistered(); } catch (e) {}
  });

  function ensureJsonEditorDiffScopeRegistered() {
    if (_diffScopeRegistered) return true;
    const diff = getXkeenDiffApi();
    if (!diff || typeof diff.registerScope !== 'function') return false;
    try {
      diff.registerScope({
        scope: 'json-editor',
        label: 'JSON Editor',
        language: 'jsonc',
        getCurrent: () => {
          try { return getCurrentValue(); } catch (e) { return ''; }
        },
        getBaseline: () => String(_savedText || ''),
        reloadFromDisk: () => _diffReloadActiveJsonFile(),
        listSnapshots: () => _diffListJsonEditorSnapshots(),
        readSnapshot: (id) => _diffReadJsonEditorSnapshot(id),
        applyText: (newText) => {
          try { setCurrentValue(String(newText == null ? '' : newText)); } catch (e) {}
        },
        applyTextToSide: (_side, newText) => {
          try { setCurrentValue(String(newText == null ? '' : newText)); } catch (e) {}
        },
        save: async () => {
          const modal = el('json-editor-modal');
          const wasOpen = !!(modal && modal.classList && !modal.classList.contains('hidden'));
          await save();
          const isClosed = !!(modal && modal.classList && modal.classList.contains('hidden'));
          return wasOpen ? isClosed : false;
        },
        saveClosesOwner: true,
      });
      _diffScopeRegistered = true;
      return true;
    } catch (e) {}
    return false;
  }

  function tagJsonEditorWithDiffScope(editor) {
    if (!editor) return;
    try {
      const actions = getXkeenEditorActionsApi();
      if (actions && typeof actions.setDiffScope === 'function') {
        actions.setDiffScope(editor, 'json-editor');
        return;
      }
    } catch (e) {}
    try { editor._xkeenDiffScope = 'json-editor'; } catch (e2) {}
  }

  function getFormattersApi() {
    try {
      if (window.XKeen && XKeen.ui && XKeen.ui.formatters) return XKeen.ui.formatters;
    } catch (e) {}
    return null;
  }

  async function ensureFormattersReady() {
    await import('./prettier_loader.js');
    await import('./formatters.js');
    return getFormattersApi();
  }

  async function getPreferPrettierFlag() {
    try {
      const api = getUiSettingsApi();
      if (!api) return false;
      if (typeof api.fetchOnce === 'function') {
        const st = await api.fetchOnce().catch(() => null);
        if (st && st.format && typeof st.format.preferPrettier === 'boolean') {
          return !!st.format.preferPrettier;
        }
      }
      if (typeof api.get === 'function') {
        const st2 = api.get();
        if (st2 && st2.format && typeof st2.format.preferPrettier === 'boolean') {
          return !!st2.format.preferPrettier;
        }
      }
    } catch (e) {}
    return false;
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

  function clearDirtyListener() {
    try {
      if (typeof _dirtyUnsub === 'function') _dirtyUnsub();
    } catch (e) {}
    _dirtyUnsub = null;
  }

  function clearTargetDirtyState(target) {
    const scope = String(target || '').trim();
    if (!scope) return;
    const api = getConfigDirtyApi();
    if (!api || typeof api.clearSource !== 'function') return;
    try { api.clearSource(scope, 'jsonEditor'); } catch (e) {}
  }

  function syncTargetDirtyState(forceDirty) {
    if (!_currentTarget) return false;
    let dirty = false;
    try {
      dirty = (typeof forceDirty === 'boolean')
        ? !!forceDirty
        : (String(getCurrentValue() || '') !== String(_savedText || ''));
    } catch (e) {
      dirty = false;
    }

    const api = getConfigDirtyApi();
    if (api && typeof api.setDirty === 'function') {
      try {
        api.setDirty(_currentTarget, 'jsonEditor', dirty, {
          label: 'JSON editor',
          summary: dirty ? 'Есть несохранённые правки в модальном JSON-редакторе.' : '',
        });
      } catch (e) {}
    }
    return dirty;
  }

  function bindDirtyListener() {
    clearDirtyListener();

    const fac = getActiveFacade();
    if (fac && typeof fac.onChange === 'function') {
      try {
        const unsub = fac.onChange(() => {
          try { syncTargetDirtyState(); } catch (e) {}
          try { validateCurrentJson(getCurrentValue(), { silent: false }); } catch (e2) {}
        });
        if (typeof unsub === 'function') {
          _dirtyUnsub = unsub;
          return;
        }
      } catch (e) {}
    }

    const textarea = el('json-editor-textarea');
    if (!textarea) return;
    const handler = () => {
      try { syncTargetDirtyState(); } catch (e) {}
      try { validateCurrentJson(getCurrentValue(), { silent: false }); } catch (e2) {}
    };
    textarea.addEventListener('input', handler);
    _dirtyUnsub = () => {
      try { textarea.removeEventListener('input', handler); } catch (e) {}
    };
  }

  function showModal(modal, source) {
    if (!modal) return false;
    const api = getModalApi();
    try {
      if (api && typeof api.open === 'function') return api.open(modal, { source: source || 'json_editor_modal' });
    } catch (e) {}
    try { modal.classList.remove('hidden'); } catch (e2) {}
    try {
      if (api && typeof api.syncBodyScrollLock === 'function') api.syncBodyScrollLock();
    } catch (e3) {}
    return true;
  }

  function hideModal(modal, source) {
    if (!modal) return false;
    const api = getModalApi();
    try {
      if (api && typeof api.close === 'function') return api.close(modal, { source: source || 'json_editor_modal' });
    } catch (e) {}
    try { modal.classList.add('hidden'); } catch (e2) {}
    try {
      if (api && typeof api.syncBodyScrollLock === 'function') api.syncBodyScrollLock();
    } catch (e3) {}
    return true;
  }


  function cmThemeFromPage() {
    const t = document.documentElement.getAttribute('data-theme');
    return t === 'light' ? 'default' : 'material-darker';
  }

  function shouldRestartAfterSave() {
    // Panel toggle; on other pages default to true.
    const cb = el('global-autorestart-xkeen');
    if (!cb) return true;
    return !!cb.checked;
  }

  function setError(msg) {
    const errorEl = el('json-editor-error');
    if (errorEl) errorEl.textContent = msg ? String(msg) : '';
  }

  function activeFileParam(kind) {
    try {
      if (window.XKeen && XKeen.state && XKeen.state.fragments && XKeen.state.fragments[kind]) {
        return String(XKeen.state.fragments[kind] || '').trim();
      }
    } catch (e) {}
    // Fallback: use the current active file label from the page config runtime contract.
    try {
      const fp = getXkeenFilePath(kind, '');
      if (!fp) return '';
      const parts = String(fp).split('/');
      const b = parts[parts.length - 1];
      return String(b || '').trim();
    } catch (e) {}
    return '';
  }

  function buildTargetUrl(target, baseUrl) {
    const active = activeFileParam(target);
    return baseUrl + (active ? ('?file=' + encodeURIComponent(active)) : '');
  }

  function setHeader(target) {
    const titleEl = el('json-editor-title');
    const fileLabelEl = el('json-editor-file-label');

    function _baseName(p, fallback) {
      try {
        if (!p) return fallback;
        const parts = String(p).split('/');
        const b = parts[parts.length - 1];
        return b || fallback;
      } catch (e) {
        return fallback;
      }
    }

    function _activeFileParam(kind) {
      try {
        if (window.XKeen && XKeen.state && XKeen.state.fragments && XKeen.state.fragments[kind]) {
          return String(XKeen.state.fragments[kind] || '').trim();
        }
      } catch (e) {}
      // Fallback: use the current active file label from the page config runtime contract.
      try {
        const fp = getXkeenFilePath(kind, '');
        const b = _baseName(fp, '');
        return b || '';
      } catch (e) {}
      return '';
    }

    if (target === 'inbounds') {
      const active = activeFileParam('inbounds');
      const base = active ? active : _baseName(getXkeenFilePath('inbounds', ''), '03_inbounds.json');
      if (titleEl) titleEl.textContent = 'Редактор ' + base;
      if (fileLabelEl) fileLabelEl.textContent = 'Файл: ' + base;
      return buildTargetUrl('inbounds', '/api/inbounds');
    }

    if (target === 'outbounds') {
      const active = activeFileParam('outbounds');
      const base = active ? active : _baseName(getXkeenFilePath('outbounds', ''), '04_outbounds.json');
      if (titleEl) titleEl.textContent = 'Редактор ' + base;
      if (fileLabelEl) fileLabelEl.textContent = 'Файл: ' + base;
      return buildTargetUrl('outbounds', '/api/outbounds');
    }

    return null;
  }

  function jsonLintAvailable(runtime) {
    const target = runtime || getCodeMirrorValidationRuntime();
    try {
      return !!(target && typeof target.validateText === 'function');
    } catch (e) {
      return false;
    }
  }

  function normalizeEngine(v) {
    const s = String(v || '').toLowerCase();
    return (s === 'monaco' || s === 'codemirror') ? s : 'codemirror';
  }

  function getEngineHelper() {
    try { return (window.XKeen && XKeen.ui && XKeen.ui.editorEngine) ? XKeen.ui.editorEngine : null; } catch (e) { return null; }
  }

  const CM6_SCOPE = 'json-modal';

  function withCm6Scope(opts) {
    return Object.assign({ cm6Scope: CM6_SCOPE }, opts || {});
  }

  function getEditorRuntime(engine, opts) {
    const helper = getEngineHelper();
    if (!helper || typeof helper.getRuntime !== 'function') return null;
    try { return helper.getRuntime(engine, withCm6Scope(opts)); } catch (e) {}
    return null;
  }

  async function ensureEditorRuntime(engine, opts) {
    const helper = getEngineHelper();
    if (!helper) return null;
    try {
      if (typeof helper.ensureRuntime === 'function') return await helper.ensureRuntime(engine, withCm6Scope(opts));
      if (typeof helper.getRuntime === 'function') return helper.getRuntime(engine, withCm6Scope(opts));
    } catch (e) {}
    return null;
  }

  function isCm6Editor(cm) {
    try {
      return !!(cm && (cm.__xkeenCm6Bridge === true || cm.__xkeen_cm6_bridge === true || cm.backend === 'cm6'));
    } catch (e) {}
    return false;
  }

  function getCodeMirrorValidationRuntime() {
    try {
      return (window.XKeen && XKeen.ui && XKeen.ui.cm6Runtime) ? XKeen.ui.cm6Runtime : null;
    } catch (e) {}
    return null;
  }

  function schemaStatusLabel(spec) {
    const label = spec && (spec.label || spec.title || spec.id);
    return String(label || '').trim();
  }

  function getJsonEditorSnippetProvider() {
    if (!_currentTarget) return null;
    return resolveEditorSnippetProvider({
      target: _currentTarget,
      file: activeFileParam(_currentTarget),
      mode: 'jsonc',
      feature: 'json-modal',
    });
  }

  function updateJsonEditorSchemaBadge(result) {
    const badge = el('json-editor-schema-status');
    if (!badge) return;
    const spec = result && result.spec ? result.spec : null;
    const ok = !!(result && result.ok && spec);
    const label = schemaStatusLabel(spec);
    badge.classList.toggle('xk-schema-on', ok);
    badge.classList.toggle('xk-schema-off', !ok);
    badge.textContent = ok && label ? `Schema: ${label}` : 'Schema: —';
    badge.setAttribute('data-tooltip', ok && label
      ? `Активна JSON-схема: ${label}.`
      : 'JSON-схема пока не загружена для текущего редактора.');
  }

  async function applyCurrentSchemaToCodeMirror(text) {
    if (!_cm) {
      updateJsonEditorSchemaBadge(null);
      return null;
    }
    try {
      const result = await applySchemaToEditor(_cm, {
        target: _currentTarget || '',
        file: _currentTarget ? activeFileParam(_currentTarget) : '',
        mode: 'jsonc',
        text: typeof text === 'string' ? text : getCurrentValue(),
        feature: 'json-modal',
      });
      updateJsonEditorSchemaBadge(result);
      return result;
    } catch (e) {
      updateJsonEditorSchemaBadge(null);
    }
    return null;
  }

  async function applyCurrentSchemaToMonaco(text) {
    if (!_monaco) {
      updateJsonEditorSchemaBadge(null);
      return null;
    }
    try {
      const result = await applySchemaToEditor(_monaco, {
        target: _currentTarget || '',
        file: _currentTarget ? activeFileParam(_currentTarget) : '',
        mode: 'jsonc',
        text: typeof text === 'string' ? text : getCurrentValue(),
        feature: 'json-modal',
      });
      updateJsonEditorSchemaBadge(result);
      return result;
    } catch (e) {
      updateJsonEditorSchemaBadge(null);
    }
    return null;
  }

  function jsonValidationMode(text) {
    return hasJsonComments(text) ? 'jsonc' : 'application/json';
  }

  function validateCurrentJson(text, opts) {
    const raw = String(text ?? '');
    const options = opts || {};
    const cm = _cm;
    const runtime = getCodeMirrorValidationRuntime();
    const mode = jsonValidationMode(raw);
    const allowComments = mode === 'jsonc';
    let result = { ok: true, diagnostics: [], summary: '' };

    try {
      if (runtime && typeof runtime.applyValidation === 'function') {
        result = runtime.applyValidation(cm || null, {
          text: raw,
          mode,
          allowComments,
        }) || result;
      } else if (runtime && typeof runtime.validateText === 'function') {
        result = runtime.validateText(raw, { mode, allowComments }) || result;
      }
    } catch (e) {}

    if (!result || typeof result !== 'object') result = { ok: true, diagnostics: [], summary: '' };

    if (cm && isCm6Editor(cm) && typeof cm.setDiagnostics === 'function') {
      try {
        cm.setDiagnostics(Array.isArray(result.diagnostics) ? result.diagnostics : []);
      } catch (e) {}
    }

    if (result.ok === false) {
      const msg = String(result.summary || 'Ошибка JSON.');
      if (!options.silent) setError(msg);
      return { ok: false, summary: msg, diagnostics: Array.isArray(result.diagnostics) ? result.diagnostics : [] };
    }

    if (!options.silent) setError('');
    return { ok: true, diagnostics: Array.isArray(result.diagnostics) ? result.diagnostics : [], summary: '' };
  }

  function createCodeMirrorFacade(cm) {
    if (!cm) return null;
    const helper = getEngineHelper();
    if (!helper || typeof helper.fromCodeMirror !== 'function') return null;
    try {
      return helper.fromCodeMirror(cm, {
        set: (value) => {
          const next = String(value ?? '');
          try { updateLintForText(cm, next); } catch (e) {}
          try { cm.setValue(next); } catch (e2) {}
          try { validateCurrentJson(next, { silent: false }); } catch (e3) {}
        },
        layout: () => {
          try { cm.refresh(); } catch (e) {}
        },
      });
    } catch (e) {}
    return null;
  }

  function createMonacoFacade(editor) {
    if (!editor) return null;
    const helper = getEngineHelper();
    if (!helper || typeof helper.fromMonaco !== 'function') return null;
    try {
      return helper.fromMonaco(editor);
    } catch (e) {}
    return null;
  }

  function getTextareaFacade() {
    const textarea = el('json-editor-textarea');
    if (!textarea) return null;
    const helper = getEngineHelper();
    if (!helper || typeof helper.fromTextarea !== 'function') return null;
    try {
      return helper.fromTextarea(textarea, { kind: 'codemirror' });
    } catch (e) {}
    return null;
  }

  function getActiveFacade() {
    if (_kind === 'monaco' && _monacoFacade) return _monacoFacade;
    if (_kind !== 'monaco' && _cmFacade) return _cmFacade;
    return getTextareaFacade();
  }

  function layoutEditorSoon(focus = false) {
    const doLayout = () => {
      const modal = el('json-editor-modal');
      const monacoHost = el('json-editor-monaco');
      const fac = getActiveFacade();
      if (!modal || !fac || typeof fac.layout !== 'function') return;
      try {
        if (modal.classList && modal.classList.contains('hidden')) return;
      } catch (e) {}
      try {
        if (_kind === 'monaco' && monacoHost && monacoHost.classList && monacoHost.classList.contains('hidden')) return;
      } catch (e) {}
      try { fac.layout(); } catch (e) {}
    };

    doLayout();
    try { requestAnimationFrame(doLayout); } catch (e) { setTimeout(doLayout, 0); }
    setTimeout(doLayout, 0);
    setTimeout(doLayout, 60);
    setTimeout(doLayout, 180);

    if (focus) {
      setTimeout(() => {
        const fac = getActiveFacade();
        try { if (fac && typeof fac.focus === 'function') fac.focus(); } catch (e) {}
      }, 0);
    }
  }

  function getViewStateStore() {
    if (_viewStateStore) return _viewStateStore;
    const helper = getEngineHelper();
    if (!helper || typeof helper.createViewStateStore !== 'function') return null;
    try {
      _viewStateStore = helper.createViewStateStore({
        buildKey: (ctx) => {
          const scope = ctx && ctx.target ? String(ctx.target || '').trim() : '';
          const file = ctx && ctx.file ? String(ctx.file || '').trim() : '';
          if (!scope) return '';
          return 'xkeen.json_editor.viewstate.v1::'
            + encodeURIComponent(scope)
            + '::'
            + encodeURIComponent(file || '__default__');
        },
      });
    } catch (e) {
      _viewStateStore = null;
    }
    return _viewStateStore;
  }

  function getViewStateContext(target) {
    const scope = String(target || _currentTarget || '').trim();
    if (!scope) return null;
    const file = activeFileParam(scope) || scope;
    return { target: scope, file };
  }

  function captureCurrentViewState() {
    const store = getViewStateStore();
    if (!store || typeof store.capture !== 'function') return null;
    return store.capture({
      engine: _kind,
      facade: getActiveFacade(),
      textarea: el('json-editor-textarea'),
      capture: () => {
        const fac = getActiveFacade();
        if (fac && typeof fac.saveViewState === 'function') {
          return fac.saveViewState({ memoryOnly: true });
        }
        return null;
      },
    });
  }

  function loadSavedViewState(target, engine) {
    const store = getViewStateStore();
    const ctx = getViewStateContext(target);
    if (!store || !ctx || typeof store.load !== 'function') return null;
    return store.load({ ctx, engine: engine || _kind });
  }

  function restoreCurrentViewState(view) {
    const store = getViewStateStore();
    if (!store || typeof store.restore !== 'function') return false;
    return !!store.restore({
      engine: _kind,
      facade: getActiveFacade(),
      textarea: el('json-editor-textarea'),
      view,
    });
  }

  function saveCurrentViewState(opts) {
    const store = getViewStateStore();
    const ctx = getViewStateContext(opts && opts.target ? opts.target : null);
    if (!store || !ctx || typeof store.save !== 'function') return null;
    return store.save({
      ctx,
      engine: (opts && opts.engine) || _kind,
      view: (opts && typeof opts.view !== 'undefined') ? opts.view : captureCurrentViewState(),
    });
  }

  function clearViewStateTracking() {
    const store = getViewStateStore();
    if (!store) return;
    try { if (typeof store.clearTimer === 'function') store.clearTimer(); } catch (e) {}
    try { if (typeof store.clearBindings === 'function') store.clearBindings(); } catch (e2) {}
  }

  function bindViewStateTracking() {
    const store = getViewStateStore();
    const ctx = getViewStateContext();
    if (!store || !ctx || typeof store.bind !== 'function') return;
    store.bind({
      ctx,
      engine: _kind,
      monaco: _kind === 'monaco' ? _monaco : null,
      codemirror: _kind === 'codemirror' ? _cm : null,
      textarea: el('json-editor-textarea'),
      waitMs: 180,
      capture: () => captureCurrentViewState(),
    });
  }

  function setEngineSelect(engine) {
    const sel = el('json-editor-engine-select');
    if (!sel) return;
    try { sel.value = normalizeEngine(engine); } catch (e) {}
  }

  function showEditorKind(kind) {
    const k = normalizeEngine(kind);
    const host = el('json-editor-monaco');

    // CodeMirror wrapper
    try {
      if (_cm && _cm.getWrapperElement) {
        const w = _cm.getWrapperElement();
        if (w) w.style.display = (k === 'codemirror') ? '' : 'none';
      }
    } catch (e) {}

    // Textarea fallback (if CM failed)
    try {
      const ta = el('json-editor-textarea');
      if (ta && !_cm) ta.style.display = (k === 'codemirror') ? '' : 'none';
    } catch (e) {}

    // Monaco host
    try {
      if (host) host.classList.toggle('hidden', k !== 'monaco');
    } catch (e) {}
  }

  async function ensureEditor(textarea) {
    if (_cm || !textarea) return _cm;

    let runtime = null;
    try {
      runtime = await ensureEditorRuntime('codemirror', {
        jsonLint: true,
        search: true,
        rulers: true,
        trailingSpace: true,
      });
      if (runtime && typeof runtime.ensureAssets === 'function') {
        await runtime.ensureAssets({
          jsonLint: true,
          search: true,
          rulers: true,
          trailingSpace: true,
        });
      }
    } catch (e) {}

    const canUseRuntime = !!(runtime && typeof runtime.create === 'function');
    if (!canUseRuntime) return null;

    const canLint = jsonLintAvailable(runtime);

    _cm = runtime.create(textarea, {
      mode: 'jsonc',
      theme: cmThemeFromPage(),
      lineNumbers: true,
      styleActiveLine: true,
      showIndentGuides: true,
      matchBrackets: true,
      showTrailingSpace: true,
      rulers: [{ column: 120 }],
      lineWrapping: true,
      gutters: ['CodeMirror-lint-markers'],
      lint: canLint,
      tabSize: 2,
      indentUnit: 2,
      indentWithTabs: false,
      extraKeys: {
        'Ctrl-F': 'findPersistent',
        'Cmd-F': 'findPersistent',
        'Ctrl-G': 'findNext',
        'Cmd-G': 'findNext',
        'Shift-Ctrl-G': 'findPrev',
        'Shift-Cmd-G': 'findPrev',
        'Ctrl-H': 'replace',
        'Shift-Ctrl-H': 'replaceAll',
      },
      viewportMargin: Infinity,
      snippetProvider: getJsonEditorSnippetProvider(),
    });

    try {
      if (_cm.getWrapperElement) {
        _cm.getWrapperElement().classList.add('xkeen-cm');
      }
    } catch (e) {}

    try { ensureJsonEditorDiffScopeRegistered(); } catch (e) {}
    try { tagJsonEditorWithDiffScope(_cm); } catch (e) {}

    try {
      const toolbarItems = getXkeenEditorToolbarMiniItems();
      if (Array.isArray(toolbarItems) && toolbarItems.length) {
        attachXkeenEditorToolbar(_cm, toolbarItems);
        placeToolbar();
      }
    } catch (e) {}

    try {
      XKeen.state.jsonModalEditor = _cm;
    } catch (e) {}

    _cmFacade = createCodeMirrorFacade(_cm);

    return _cm;
  }

  async function ensureMonacoEditor(initialText) {
    const host = el('json-editor-monaco');
    if (_monacoFacade && _monaco) return _monacoFacade;
    if (!host) return null;

    const runtime = await ensureEditorRuntime('monaco');
    if (!runtime || typeof runtime.create !== 'function') return null;

    _monaco = await runtime.create(host, {
      language: 'json',
      readOnly: false,
      value: String(initialText ?? ''),
      tabSize: 2,
      insertSpaces: true,
      wordWrap: 'on',
      snippetProvider: getJsonEditorSnippetProvider(),
    });

    try { await applyCurrentSchemaToMonaco(initialText); } catch (e) {}
    if (_monaco) {
      try { ensureJsonEditorDiffScopeRegistered(); } catch (e) {}
      try { tagJsonEditorWithDiffScope(_monaco); } catch (e) {}
      _monacoFacade = createMonacoFacade(_monaco);
    }
    return _monacoFacade;
  }

  function getCurrentValue() {
    const fac = getActiveFacade();
    try {
      if (fac && typeof fac.get === 'function') return String(fac.get() || '');
    } catch (e) {}
    return '';
  }

  function setCurrentValue(text) {
    const v = String(text ?? '');
    const fac = getActiveFacade();
    try {
      if (fac && typeof fac.set === 'function') {
        fac.set(v);
        return;
      }
    } catch (e) {}
    const textarea = el('json-editor-textarea');
    if (textarea) textarea.value = v;
  }

  async function switchEngine(nextEngine, opts) {
    const next = normalizeEngine(nextEngine);
    if (next === _kind) return;

    const prevText = getCurrentValue();
    const preservedView = captureCurrentViewState();
    let cmCursor = null;
    let cmScroll = null;
    try { if (_cm) cmCursor = _cm.getCursor(); } catch (e) {}
    try { if (_cm) cmScroll = _cm.getScrollInfo(); } catch (e) {}

    _kind = next;
    setEngineSelect(_kind);

    if (_kind === 'monaco') {
      const fac = await ensureMonacoEditor(prevText);
      if (fac) {
        try { fac.set(prevText); } catch (e) {}
        try { await applyCurrentSchemaToMonaco(prevText); } catch (e2) {}
        try { setError(''); } catch (e3) {}
        try { fac.layout(); } catch (e3) {}
        try { fac.focus(); } catch (e4) {}
      }
    } else {
      const textarea = el('json-editor-textarea');
      const cm = await ensureEditor(textarea);
      const fac = _cmFacade || createCodeMirrorFacade(cm);
      if (cm) {
        try { cm.setOption('theme', cmThemeFromPage()); } catch (e) {}
        try { if (fac && typeof fac.set === 'function') fac.set(prevText); } catch (e) {}
        try { await applyCurrentSchemaToCodeMirror(prevText); } catch (e) {}
        try { validateCurrentJson(prevText, { silent: false }); } catch (e2) {}
        try {
          if (cmCursor) cm.setCursor(cmCursor);
          if (cmScroll && typeof cm.scrollTo === 'function') cm.scrollTo(cmScroll.left || 0, cmScroll.top || 0);
        } catch (e) {}
        setTimeout(() => {
          try { if (fac && typeof fac.layout === 'function') fac.layout(); } catch (e) {}
          try { if (fac && typeof fac.focus === 'function') fac.focus(); } catch (e2) {}
        }, 0);
      } else if (textarea) {
        textarea.value = prevText;
        updateJsonEditorSchemaBadge(null);
        try { validateCurrentJson(prevText, { silent: false }); } catch (e) {}
        textarea.focus();
      }
    }

    showEditorKind(_kind);
    try { if (preservedView) restoreCurrentViewState(preservedView); } catch (e) {}
    try { layoutEditorSoon(true); } catch (e) {}
    try { bindViewStateTracking(); } catch (e) {}
    try { bindDirtyListener(); } catch (e) {}
    try { syncTargetDirtyState(); } catch (e) {}

    // Persist as global preference (best-effort)
    try {
      const helper = getEngineHelper();
      if (helper && typeof helper.set === 'function' && !(opts && opts.noPersist)) {
        helper.set(_kind);
      }
    } catch (e) {}
  }

  function ensureWired() {
    if (_inited) return;
    _inited = true;

    const modal = el('json-editor-modal');
    const closeBtn = el('json-editor-close-btn');
    const cancelBtn = el('json-editor-cancel-btn');
    const saveBtn = el('json-editor-save-btn');
    const formatBtn = el('json-editor-format-btn');
    const engineSel = el('json-editor-engine-select');
    if (modal) {
      mobileLayout.addEventListener('change', placeToolbar);
      placeToolbar();
    }

    const onClose = async (e) => {
      if (e && e.preventDefault) e.preventDefault();
      const ok = await confirmCloseIfDirty();
      if (!ok) return;
      close();
    };

    if (closeBtn) closeBtn.addEventListener('click', onClose);
    if (cancelBtn) cancelBtn.addEventListener('click', onClose);

    if (saveBtn) {
      saveBtn.addEventListener('click', (e) => {
        e.preventDefault();
        save();
      });
    }

    if (formatBtn) {
      formatBtn.addEventListener('click', (e) => {
        e.preventDefault();
        formatCurrent();
      });
    }

    if (engineSel && !(engineSel.dataset && engineSel.dataset.xkeenWired === '1')) {
      engineSel.addEventListener('change', (e) => {
        const v = e && e.target ? e.target.value : null;
        switchEngine(v);
      });
      if (engineSel.dataset) engineSel.dataset.xkeenWired = '1';
    }

    // Sync with global engine changes (best-effort)
    try {
      const helper = getEngineHelper();
      if (helper && typeof helper.onChange === 'function') {
        if (_engineUnsub) { try { _engineUnsub(); } catch (e) {} }
        _engineUnsub = helper.onChange((d) => {
          try {
            const m = el('json-editor-modal');
            if (!m || m.classList.contains('hidden')) return;
            const eng = normalizeEngine(d && d.engine);
            if (eng && eng !== _kind) switchEngine(eng, { noPersist: true });
          } catch (e) {}
        });
      }
    } catch (e) {}

    try {
      const settingsApi = getUiSettingsApi();
      if (settingsApi && typeof settingsApi.subscribe === 'function' && !_settingsUnsub) {
        _settingsUnsub = settingsApi.subscribe(() => {
          try {
            const modal = el('json-editor-modal');
            if (!modal || modal.classList.contains('hidden') || !_currentTarget) return;
            const active = _kind === 'monaco' ? applyCurrentSchemaToMonaco() : applyCurrentSchemaToCodeMirror();
            Promise.resolve(active).catch(() => null);
          } catch (e) {}
        });
      }
    } catch (e) {}

    if (!_modalResizeWired) {
      _modalResizeWired = true;
      document.addEventListener('xkeen-modal-resize', (event) => {
        const modalId = String(event && event.detail && event.detail.modal || '').trim();
        if (modalId && modalId !== 'json-editor-modal') return;
        if (!_currentTarget) return;
        layoutEditorSoon();
      });
    }

  }

  async function open(target) {
    ensureWired();

    const url = setHeader(target);
    if (!url) return;

    const modal = el('json-editor-modal');
    const textarea = el('json-editor-textarea');
    if (!modal || !textarea) return;

    try { saveCurrentViewState(); } catch (e) {}
    try { clearViewStateTracking(); } catch (e) {}
    try { clearDirtyListener(); } catch (e) {}
    try { clearTargetDirtyState(_currentTarget); } catch (e) {}
    _currentTarget = target;
    try { clearTargetDirtyState(_currentTarget); } catch (e) {}
    setError('');
    showModal(modal, 'json_editor_open');

    // Adopt preferred engine (server/local). Default is CodeMirror.
    try {
      const helper = getEngineHelper();
      if (helper && typeof helper.ensureLoaded === 'function') {
        await helper.ensureLoaded();
      }
      const pref = helper && typeof helper.get === 'function' ? helper.get() : 'codemirror';
      _kind = normalizeEngine(pref);
      setEngineSelect(_kind);
    } catch (e) {
      _kind = 'codemirror';
      setEngineSelect(_kind);
    }

    try {
      const res = await fetch(url, { method: 'GET' });
      if (!res.ok) {
        setError('Не удалось загрузить конфиг.');
        return;
      }

      const data = await res.json().catch(() => ({}));
      const finalText = (data && typeof data.text === 'string')
        ? data.text
        : (data && data.config ? JSON.stringify(data.config, null, 2) : '{}');
      _savedText = String(finalText || '');

      // JSONC sidecar status (no absolute paths in UI)
      try {
        const badge = el('json-editor-comments-status');
        if (badge) {
          const hasSidecar = !!(data && data.raw_path);
          badge.classList.toggle('xk-comments-on', hasSidecar);
          badge.classList.toggle('xk-comments-off', !hasSidecar);
          badge.textContent = hasSidecar ? 'Комментарии: включены' : 'Комментарии: выключены';
        }
      } catch (e) {}

      if (_kind === 'monaco') {
        await ensureMonacoEditor(finalText || '');
        try {
          if (_monacoFacade) {
            _monacoFacade.set(finalText || '');
            try { await applyCurrentSchemaToMonaco(finalText || ''); } catch (e2) {}
            setError('');
            _monacoFacade.focus();
            _monacoFacade.layout();
          }
        } catch (e) {}
      } else {
        const cm = await ensureEditor(textarea);
        const fac = _cmFacade || createCodeMirrorFacade(cm);
        if (cm) {
          try { cm.setOption('theme', cmThemeFromPage()); } catch (e) {}
          try { if (fac && typeof fac.set === 'function') fac.set(finalText || ''); } catch (e) {}
          try { await applyCurrentSchemaToCodeMirror(finalText || ''); } catch (e) {}
          try { validateCurrentJson(finalText || '', { silent: false }); } catch (e2) {}
          setTimeout(() => {
            try { if (fac && typeof fac.layout === 'function') fac.layout(); } catch (e) {}
            try { if (fac && typeof fac.focus === 'function') fac.focus(); } catch (e2) {}
          }, 0);
        } else {
          textarea.value = finalText || '';
          updateJsonEditorSchemaBadge(null);
          try { validateCurrentJson(finalText || '', { silent: false }); } catch (e) {}
          textarea.focus();
        }
      }

      showEditorKind(_kind);
      try {
        const savedView = loadSavedViewState(_currentTarget, _kind);
        if (savedView) restoreCurrentViewState(savedView);
      } catch (e) {}
      try { layoutEditorSoon(true); } catch (e) {}
      try { bindViewStateTracking(); } catch (e) {}
      try { bindDirtyListener(); } catch (e) {}
      try { syncTargetDirtyState(false); } catch (e) {}
    } catch (e) {
      console.error(e);
      setError('Ошибка загрузки конфига.');
    }
  }

  function close() {
    const target = _currentTarget;
    try { saveCurrentViewState(); } catch (e) {}
    try { clearViewStateTracking(); } catch (e) {}
    const modal = el('json-editor-modal');
    if (modal) hideModal(modal, 'json_editor_close');
    try { clearDirtyListener(); } catch (e) {}
    try { if (_cm) clearSchemaFromEditor(_cm, { feature: 'json-modal' }); } catch (e) {}
    try { if (_monaco) clearSchemaFromEditor(_monaco, { feature: 'json-modal' }); } catch (e2) {}
    try { updateJsonEditorSchemaBadge(null); } catch (e) {}
    try { if (_cm && typeof _cm.clearDiagnostics === 'function') _cm.clearDiagnostics(); } catch (e3) {}
    try { clearTargetDirtyState(target); } catch (e4) {}
    setError('');
    _currentTarget = null;
    _savedText = '';
  }

  function isDirty() {
    if (!_currentTarget) return false;
    try {
      return String(getCurrentValue() || '') !== String(_savedText || '');
    } catch (e) {
      return false;
    }
  }

  async function confirmCloseIfDirty() {
    if (!isDirty()) return true;

    const target = String(_currentTarget || 'config');
    const message = 'В JSON-редакторе ' + target + ' есть несохранённые изменения. Закрыть и потерять их?';

    try {
      if (window.XKeen && XKeen.ui && typeof XKeen.ui.confirm === 'function') {
        return await XKeen.ui.confirm({
          title: 'Закрыть редактор?',
          message,
          okText: 'Закрыть',
          cancelText: 'Остаться',
          danger: true,
        });
      }
    } catch (e) {}

    try {
      return !!window.confirm(message);
    } catch (e) {}
    return false;
  }



  function hasJsonComments(text) {
    const t = String(text || '');
    // Rough detection: ignore URLs by requiring comment token not preceded by ':'
    return /(^|[^:])\/\/|\n\s*#|\/\*/.test(t);
  }

  function updateLintForText(cm, text) {
    if (!cm) return;
    if (isCm6Editor(cm)) {
      try { validateCurrentJson(text, { silent: false }); } catch (e) {}
      return;
    }
    try {
      const canLint = jsonLintAvailable();
      cm.setOption('lint', canLint && !hasJsonComments(text));
    } catch (e) {}
  }

  async function formatCurrent() {
    ensureWired();
    const text = String(getCurrentValue() || '');
    if (!text.trim()) {
      setError('Пустой JSON.');
      return;
    }
    setError('');

    let preferPrettier = false;
    try {
      preferPrettier = await getPreferPrettierFlag();
    } catch (e) {
      preferPrettier = false;
    }

    if (preferPrettier) {
      try {
        await ensureFormattersReady();
      } catch (e) {}

      try {
        const formatters = getFormattersApi();
        if (formatters && typeof formatters.formatJson === 'function') {
          const parser = hasJsonComments(text) ? 'jsonc' : 'json';
          const result = await formatters.formatJson(text, { parser });
          if (result && result.ok === true && typeof result.text === 'string') {
            const pretty = String(result.text || '');
            setCurrentValue(pretty);
            try {
              const fac = getActiveFacade();
              if (fac && typeof fac.focus === 'function') fac.focus();
            } catch (e) {}
            toast('JSON отформатирован.', false);
            return;
          }
        }
      } catch (e) {
        // Fallback to server formatter below.
      }
    }

    try {
      const res = await fetch('/api/json/format', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data || data.ok !== true || typeof data.text !== 'string') {
        const msg = 'Ошибка форматирования: ' + ((data && data.error) || res.statusText || ('HTTP ' + res.status));
        setError(msg);
        toast(msg, true);
        return;
      }

      const next = String(data.text || '');
      setCurrentValue(next);
      try {
        const fac = getActiveFacade();
        if (fac && typeof fac.focus === 'function') fac.focus();
      } catch (e) {}
      toast('JSON отформатирован.', false);
    } catch (e) {
      console.error(e);
      const msg = 'Ошибка форматирования.';
      setError(msg);
      toast(msg, true);
    }
  }

  async function save() {
    ensureWired();

    if (!_currentTarget) return false;

    const target = _currentTarget;
    const text = String(getCurrentValue() || '');
    if (text === null || typeof text !== 'string') return false;
    const validation = validateCurrentJson(text, { silent: false });
    if (validation && validation.ok === false) {
      const msg = String(validation.summary || 'Ошибка JSON.');
      setError(msg);
      toast(msg, true);
      try {
        const fac = getActiveFacade();
        if (fac && typeof fac.focus === 'function') fac.focus();
      } catch (e) {}
      return false;
    }
    // Send raw JSON/JSONC text to backend (keeps comments).
    const url = target === 'inbounds'
      ? buildTargetUrl('inbounds', '/api/inbounds')
      : buildTargetUrl('outbounds', '/api/outbounds');
    const restart = shouldRestartAfterSave();
    const requestUrl = restart
      ? (url + (url.indexOf('?') === -1 ? '?async=1' : '&async=1'))
      : url;

    try {
      const res = await fetch(requestUrl, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          text,
          restart,
        }),
      });

      const data = await res.json().catch(() => ({}));

      if (!res.ok || !data || data.ok !== true) {
        const msg = 'Ошибка сохранения: ' + ((data && data.error) || res.statusText || ('HTTP ' + res.status));
        setError(msg);
        toast(msg, true);
        return;
      }

      _savedText = text;
      close();

      // Refresh related panels (modular)
      try {
        // The Xray cards are asked for only here, and by a dynamic import: a
        // static one made every page with this window load the whole Xray
        // outbounds code, a Mihomo-only panel included.
        if (target === 'inbounds') {
          const { getInboundsApi } = await loadModulePart('engine.xray', 'inbounds');
          const inboundsApi = getInboundsApi();
          if (inboundsApi && typeof inboundsApi.load === 'function') {
            await inboundsApi.load();
          }
        }
        if (target === 'outbounds') {
          const { getOutboundsApi } = await loadModulePart('engine.xray', 'outbounds');
          const outboundsApi = getOutboundsApi();
          if (outboundsApi && typeof outboundsApi.load === 'function') {
            await outboundsApi.load();
          }
        }
      } catch (e) {
        console.error(e);
      }
      function _baseNameForSaveToast(p, fallback) {
        try {
          if (!p) return fallback;
          const parts = String(p).split(/[\\/]/);
          const b = parts[parts.length - 1];
          return b || fallback;
        } catch (e) {
          return fallback;
        }
      }

      const saveFiles = getXkeenPageFilesConfig();
      const saveLabel = target === 'inbounds'
        ? _baseNameForSaveToast(saveFiles.inbounds, '03_inbounds.json')
        : _baseNameForSaveToast(saveFiles.outbounds, '04_outbounds.json');
      const restartJobId = (data && (data.restart_job_id || data.job_id || data.restartJobId))
        ? String(data.restart_job_id || data.job_id || data.restartJobId)
        : '';

      if ((!data || !data.restarted) && !(restart && restartJobId)) {
        // Show correct file name (supports *_hys2 variants)
        function _baseName(p, fallback) {
          try {
            if (!p) return fallback;
            const parts = String(p).split(/[\\/]/);
            const b = parts[parts.length - 1];
            return b || fallback;
          } catch (e) {
            return fallback;
          }
        }

        const files = getXkeenPageFilesConfig();
        const label = target === 'inbounds'
          ? _baseName(files.inbounds, '03_inbounds.json')
          : _baseName(files.outbounds, '04_outbounds.json');

        toast(label + ' сохранён.', false);
      }

      if (restart && restartJobId) {
        const result = await streamRestartJob(restartJobId, 'xkeen -restart (job)...\n');
        const ok = !!(result && result.ok);
        if (ok) {
          toast(saveLabel + ' сохранён, xkeen перезапущен.', false);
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
          toast(saveLabel + ' сохранён, но перезапуск xkeen завершился с ошибкой.', true);
        }
      } else {
        try { refreshRestartLog(); } catch (e) {}
      }
    } catch (e) {
      console.error(e);
      setError('Ошибка сохранения.');
      toast('Ошибка сохранения.', true);
    }
  }

  XKeen.jsonEditor.init = ensureWired;
  XKeen.jsonEditor.open = open;
  XKeen.jsonEditor.close = close;
  XKeen.jsonEditor.isDirty = isDirty;
  XKeen.jsonEditor.save = save;
})();
