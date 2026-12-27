import { animateDisclosureChange, animateScreenEnter, cancelAnimation, setDisclosureDisplay } from 'xk-core/js/pages/screen_motion.js';
import { getMihomoConfigOperations } from './mihomo_config_operations.js';
import { loadModulePart } from 'xk-core/js/features/module_parts.js';
import { formatSubscriptionUsage } from 'xk-core/js/features/subscription_usage.js';
import { initEditorToolbarMenu } from 'xk-core/js/ui/editor_toolbar_menu.js';
import {
  clearSharedMihomoEditor,
  confirmMihomoAction,
  escapeMihomoHtml,
  getMihomoCommandJobApi,
  getMihomoEditorActionsApi,
  getMihomoEditorEngineApi,
  getMihomoFormattersApi,
  getSharedMihomoEditor,
  setSharedMihomoEditor,
} from './mihomo_runtime.js';
import {
  ansiToXkeenHtml,
  attachXkeenEditorToolbar,
  buildXkeenEditorCommonKeys,
  getXkeenDiffApi,
  getXkeenEditorActionsApi,
  getXkeenEditorToolbarDefaultItems,
  getXkeenEditorToolbarIcons,
  getXkeenEditorToolbarMiniItems,
  getXkeenFilePath,
  getXkeenPageFlagsConfig,
  getXkeenUiApi,
  getXkeenSettingsApi,
  setXkeenPageConfigValue,
} from 'xk-core/js/features/xkeen_runtime.js';
import { loadEditorSchema, resolveEditorSnippetProvider } from 'xk-core/js/ui/editor_schema.js';
import { iconHtml } from 'xk-core/js/ui/operator_icons.js';
import { countryFlag, nodeCountryCode, nodeDisplayName } from 'xk-core/js/ui/country_flags.js';
import { MOBILE_LAYOUT_QUERY } from 'xk-core/js/ui/responsive.js';

let mihomoPanelModuleApi = null;

(() => {
  'use strict';

  // Mihomo panel (editor + templates + validate + profiles/backups) extracted from main.js.
  // Canonical module API:
  //   mihomoPanelApi.init()
  //   mihomoPanelApi.loadConfig/saveConfig
  //   mihomoPanelApi.validateFromEditor/saveAndRestart
  //   mihomoPanelApi.loadProfiles/loadBackups/cleanBackups
  // Legacy globals are published by features/compat/mihomo_panel.js.

  const MP = mihomoPanelModuleApi || {};
  mihomoPanelModuleApi = MP;

  const IDS = {
    view: 'view-mihomo',
    textarea: 'mihomo-editor',
    monacoHost: 'mihomo-editor-monaco',
    engineSelect: 'mihomo-editor-engine-select',
    editorMeta: 'mihomo-editor-meta',
    editorYamlBadge: 'mihomo-editor-yaml-badge',
    editorSchemaBadge: 'mihomo-editor-schema-badge',
    status: 'mihomo-status',
    body: 'mihomo-body',
    arrow: 'mihomo-arrow',

    btnLoad: 'mihomo-load-btn',
    btnSave: 'mihomo-save-btn',
    btnFormatYaml: 'mihomo-format-yaml-btn',
    btnValidate: 'mihomo-validate-btn',
    btnSaveRestart: 'mihomo-save-restart-btn',
    btnOpenZashboardUi: 'mihomo-open-zashboard-btn',

    // Templates
    tplSelect: 'mihomo-template-select',
    tplRefresh: 'mihomo-templates-refresh-btn',
    tplLoad: 'mihomo-template-load-btn',
    tplSaveFromEditor: 'mihomo-template-savefromeditor-btn',

    // Profiles/backups panel
    profilesHeader: 'mihomo-profiles-link',
    profilesPanel: 'mihomo-profiles-panel',
    profilesRefresh: 'mihomo-refresh-profiles-btn',
    profilesList: 'mihomo-profiles-list',
    newProfileName: 'mihomo-new-profile-name',

    backupsRefresh: 'mihomo-refresh-backups-btn',
    backupsList: 'mihomo-backups-list',
    backupsActiveOnly: 'mihomo-backups-active-only',
    backupsActiveProfileLabel: 'mihomo-backups-active-profile-label',
    backupsCleanLimit: 'mihomo-backups-clean-limit',
    backupsCleanBtn: 'mihomo-backups-clean-btn',

    // Validation modal
    validationModal: 'mihomo-validation-modal',
    validationBody: 'mihomo-validation-modal-body',
    validationKicker: 'mihomo-validation-modal-kicker',
    validationTitle: 'mihomo-validation-modal-title',
    validationSubtitle: 'mihomo-validation-modal-subtitle',
    validationIcon: 'mihomo-validation-modal-icon',
    validationLeadTitle: 'mihomo-validation-modal-lead-title',
    validationLeadDesc: 'mihomo-validation-modal-lead-desc',
    validationBadge: 'mihomo-validation-modal-badge',
    validationGrid: 'mihomo-validation-grid',
    validationSummaryWrap: 'mihomo-validation-summary-wrap',
    validationSummary: 'mihomo-validation-summary',
    validationExplainWrap: 'mihomo-validation-explain-wrap',
    validationExplain: 'mihomo-validation-explain',
    validationSidePanel: 'mihomo-validation-side-panel',
    validationLogWrap: 'mihomo-validation-log-wrap',
    validationCopyBtn: 'mihomo-validation-copy-btn',
    validationCopyStatus: 'mihomo-validation-copy-status',
  };

  let _inited = false;
  let _cm = null;
  let _engine = 'codemirror';
  let _monaco = null;
  let _monacoFacade = null;
  let _engineTouched = false;
  let _engineSyncing = false;
  let _templates = [];
  let _templatesLoaded = false;
  let _chosenTemplateName = null;
  let _activeProfileName = null;
  let _lastValidationPayload = null;
  let _validationCopyResetTimer = null;
  let _mihomoSchemaState = null;
  let _mihomoYamlSchemaModulePromise = null;
  let _mihomoSchemaValidationTimer = null;

  // Editor dirty tracking (to avoid accidental overwrites when loading templates/config).
  let _editorDirty = false;
  let _suppressDirty = false;
  let _lastTemplateSelectValue = '';
  let _monacoDirtyDisposable = null;

  // Snapshot of last "clean" text — used as the on-disk baseline for diff viewer.
  let _diffBaselineText = '';
  let _diffScopeRegistered = false;

  // Monaco fullscreen (CSS-driven)
  let _monacoFsWired = false;

  async function ensureFormattersReady() {
    await import('xk-core/js/ui/prettier_loader.js');
    await import('xk-core/js/ui/formatters.js');
    return getMihomoFormattersApi();
  }

  // YAML error marker (CodeMirror only; backend validate / Prettier errors).
  let _yamlErrorLine = null;
  let _yamlErrorLineHandle = null;
  let _viewStateStore = null;
  let _restartLogModulePromise = null;
  let _mihomoUiSettingsSyncWired = false;
  let _mihomoConfigChangeSyncWired = false;
  // A DNS operation may update config.yaml before this editor is mounted.
  // Keep that change queued until the Mihomo panel is ready to read it.
  let _configReloadPending = false;

  function $(id) {
    return document.getElementById(id);
  }

  function loadRestartLogModule() {
    if (!_restartLogModulePromise) {
      _restartLogModulePromise = import('xk-core/js/features/restart_log.js').catch((error) => {
        _restartLogModulePromise = null;
        throw error;
      });
    }
    return _restartLogModulePromise;
  }

  async function getRestartLogFeatureApi() {
    try {
      const mod = await loadRestartLogModule();
      const api = mod && typeof mod.getRestartLogApi === 'function' ? mod.getRestartLogApi() : null;
      return api || null;
    } catch (e) {}
    return null;
  }

  function refreshRestartLog() {
    void getRestartLogFeatureApi().then((api) => {
      if (api && typeof api.load === 'function') return api.load();
      return null;
    }).catch(() => {});
    return null;
  }

  function escapeHtml(s) {
    return escapeMihomoHtml(s);
  }

  async function confirmAction(opts, fallbackText) {
    return confirmMihomoAction(opts, fallbackText);
  }

  function setStatus(msg, isError, noToast) {
    const el = $(IDS.status);
    if (el) el.textContent = String(msg ?? '');
    if (noToast) return;
    try {
      if (msg) toast(String(msg), !!isError);
    } catch (e) {}
  }

  function schemaStatusLabel(spec) {
    const label = spec && (spec.label || spec.title || spec.id);
    return String(label || '').trim();
  }

  function updateMihomoSchemaBadge(result) {
    const badge = $(IDS.editorSchemaBadge);
    if (!badge) return;
    const spec = result && result.spec ? result.spec : null;
    const ok = !!(result && result.ok && spec);
    const label = schemaStatusLabel(spec);
    badge.textContent = ok && label ? `Schema: ${label}` : 'Schema: —';
    badge.classList.toggle('is-ok', ok);
    badge.classList.toggle('is-muted', !ok);
    badge.classList.toggle('is-bad', !!(result && result.reason === 'schema-load-failed'));
    badge.setAttribute('data-tooltip', ok && label
      ? `Активна схема: ${label}.`
      : 'JSON-схема Mihomo пока не загружена.');
  }

  function updateMihomoYamlBadge(result) {
    const badge = $(IDS.editorYamlBadge);
    if (!badge) return;

    if (!result || result.empty) {
      badge.textContent = 'YAML: —';
      badge.classList.remove('is-ok', 'is-bad', 'is-warn');
      badge.classList.add('is-muted');
      badge.setAttribute('data-tooltip', 'Локальная YAML-проверка пока не выполнялась.');
      return;
    }

    const ok = !!result.ok;
    const parseOk = result.parseOk !== false;
    badge.textContent = ok ? 'YAML: OK' : (parseOk ? 'YAML: schema' : 'YAML: syntax');
    badge.classList.toggle('is-ok', ok);
    badge.classList.toggle('is-bad', !ok);
    badge.classList.toggle('is-muted', false);
    badge.classList.toggle('is-warn', !ok && parseOk);
    badge.setAttribute('data-tooltip', result.summary
      ? String(result.summary)
      : (ok ? 'YAML и локальная схема не нашли ошибок.' : 'Локальная проверка YAML нашла проблему.'));
  }

  function getMonacoApi() {
    try {
      return window.monaco || null;
    } catch (e) {}
    return null;
  }

  function getUiSettingsApi() {
    return getXkeenSettingsApi();
  }

  function isMihomoExpertModeEnabled() {
    try {
      const api = getUiSettingsApi();
      if (api && typeof api.isEditorExpertModeEnabled === 'function') return api.isEditorExpertModeEnabled();
      if (api && typeof api.get === 'function') {
        const settings = api.get();
        const editor = (settings && settings.editor && typeof settings.editor === 'object') ? settings.editor : {};
        return editor.expertModeEnabled === true;
      }
    } catch (e) {}
    return false;
  }

  async function loadMihomoYamlSchemaModule() {
    if (_mihomoYamlSchemaModulePromise) return _mihomoYamlSchemaModulePromise;
    _mihomoYamlSchemaModulePromise = import('xk-core/js/ui/yaml_schema.js').catch((error) => {
      _mihomoYamlSchemaModulePromise = null;
      throw error;
    });
    return _mihomoYamlSchemaModulePromise;
  }

  function getMihomoYamlAssistOptions() {
    return {
      getSchema() {
        try {
          return _mihomoSchemaState && _mihomoSchemaState.schema ? _mihomoSchemaState.schema : null;
        } catch (e) {}
        return null;
      },
      snippetProvider: getMihomoSnippetProvider(),
    };
  }

  function getMihomoSnippetProvider() {
    return resolveEditorSnippetProvider({
      target: 'mihomo',
      file: 'config.yaml',
      mode: 'yaml',
      feature: 'mihomo',
    });
  }

  let _mihomoQuickFixProvider = null;
  let _mihomoQuickFixProviderPromise = null;
  let _mihomoQuickFixProviderProxy = null;
  function getMihomoQuickFixProvider() {
    if (isMihomoExpertModeEnabled()) return null;
    if (_mihomoQuickFixProvider) return _mihomoQuickFixProvider;
    if (_mihomoQuickFixProviderProxy) return _mihomoQuickFixProviderProxy;
    const uiApi = getXkeenUiApi();
    const ensureCapability = uiApi && uiApi.editorCapabilities && uiApi.editorCapabilities.ensure;
    if (!_mihomoQuickFixProviderPromise) {
      _mihomoQuickFixProviderPromise = Promise.resolve(
        typeof ensureCapability === 'function' ? ensureCapability('quick-fix') : true
      ).then((ok) => {
        if (!ok) return null;
        return import('xk-core/js/ui/schema_quickfixes.js')
          .then(({ createMihomoQuickFixProvider }) => {
            _mihomoQuickFixProvider = createMihomoQuickFixProvider();
            try {
              const ui = getXkeenUiApi();
              if (!ui) return _mihomoQuickFixProvider;
              ui.editorQuickFixProviders = ui.editorQuickFixProviders || {};
              ui.editorQuickFixProviders.mihomo = _mihomoQuickFixProvider;
            } catch (e) {}
            return _mihomoQuickFixProvider;
          });
      })
        .catch(() => null);
    }
    _mihomoQuickFixProviderProxy = {
      kind: 'mihomo',
      ready: _mihomoQuickFixProviderPromise,
      getQuickFixes(request = {}) {
        try {
          return _mihomoQuickFixProvider && typeof _mihomoQuickFixProvider.getQuickFixes === 'function'
            ? _mihomoQuickFixProvider.getQuickFixes(request)
            : [];
        } catch (e) {
          return [];
        }
      },
    };
    return _mihomoQuickFixProviderProxy;
  }

  async function ensureMihomoSchemaDocument() {
    if (_mihomoSchemaState && _mihomoSchemaState.schema) {
      return { ok: true, spec: _mihomoSchemaState.spec, schema: _mihomoSchemaState.schema };
    }
    const loaded = await loadEditorSchema({
      target: 'mihomo',
      file: 'config.yaml',
      mode: 'yaml',
      feature: 'mihomo',
    });
    if (loaded && loaded.ok && loaded.schema) {
      _mihomoSchemaState = {
        spec: loaded.spec || null,
        schema: loaded.schema,
      };
    }
    updateMihomoSchemaBadge(loaded);
    return loaded;
  }

  function hasInitialMihomoConfig() {
    try {
      return !!getXkeenPageFlagsConfig().mihomoConfigExists;
    } catch (e) {}
    return true;
  }

  function cmThemeFromPage() {
    const t = document.documentElement.getAttribute('data-theme');
    return t === 'light' ? 'default' : 'material-darker';
  }


  // -------------------------- engine toggle (CodeMirror / Monaco) --------------------------
  function normalizeEngine(v) {
    const s = String(v || '').toLowerCase();
    return (s === 'monaco' || s === 'codemirror') ? s : 'codemirror';
  }

  function getEngineHelper() {
    return getMihomoEditorEngineApi();
  }

  function getEditorActions() {
    return getMihomoEditorActionsApi();
  }

  function getSharedEditor() {
    return _cm || getSharedMihomoEditor();
  }

  const CM6_SCOPE = 'mihomo-panel';

  function withCm6Scope(opts) {
    return Object.assign({ cm6Scope: CM6_SCOPE, scope: CM6_SCOPE }, opts || {});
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

  function isCm6Runtime(runtime) {
    try { return !!(runtime && runtime.backend === 'cm6'); } catch (e) {}
    return false;
  }

  function isCm6Editor(editor) {
    try {
      if (!editor) return false;
      if (editor.__xkeenCm6Bridge || editor.backend === 'cm6') return true;
      const wrap = (typeof editor.getWrapperElement === 'function') ? editor.getWrapperElement() : null;
      return !!(wrap && wrap.classList && wrap.classList.contains('xkeen-cm6-editor'));
    } catch (e) {}
    return false;
  }

  function disposeCodeMirrorEditor(editor) {
    if (!editor) return false;
    try { if (typeof editor.dispose === 'function') return !!editor.dispose(); } catch (e) {}
    try {
      if (typeof editor.toTextArea === 'function') {
        editor.toTextArea();
        return true;
      }
    } catch (e) {}
    return false;
  }

  function showNode(node) {
    if (!node) return;
    try { node.classList.remove('hidden'); } catch (e) {}
    try { node.style.display = ''; } catch (e2) {}
  }

  function hideNode(node) {
    if (!node) return;
    try { node.classList.add('hidden'); } catch (e) {}
    try { node.style.display = 'none'; } catch (e2) {}
  }

  function cmWrapper(cm) {
    try { return (cm && typeof cm.getWrapperElement === 'function') ? cm.getWrapperElement() : null; } catch (e) { return null; }
  }

  function showCmToolbar(show) {
    try {
      const cm = getSharedEditor();
      if (cm && cm._xkeenToolbarEl) cm._xkeenToolbarEl.style.display = show ? '' : 'none';
    } catch (e) {}
  }

  // Fallback fullscreen button in the engine header (for Monaco mode when CodeMirror isn't loaded yet)
  function ensureHeaderFsButton() {
    try {
      const sel = $(IDS.engineSelect);
      const wrap = sel && sel.closest ? sel.closest('.xk-editor-engine') : null;
      const host = wrap || $(IDS.view) || document.body;
      if (!host || !host.querySelector) return null;

      const existing = host.querySelector('button.xk-mihomo-fs-btn');
      if (existing) return existing;

      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'xkeen-cm-tool xk-mihomo-fs-btn';
      try { btn.dataset.tip = 'Фулскрин (F11 / Esc)'; } catch (e) {}
      try { btn.dataset.actionId = 'fs_hdr'; } catch (e) {}
      const icons = getXkeenEditorToolbarIcons();
      btn.innerHTML = icons.fullscreen || iconHtml('fullscreen');

      btn.addEventListener('click', (e) => {
        try { e.preventDefault(); e.stopPropagation(); } catch (err) {}
        try { toggleEditorFullscreen(getSharedEditor()); } catch (err) {}
      });

      // Place it right next to the engine select.
      if (wrap) wrap.appendChild(btn);
      else host.appendChild(btn);

      return btn;
    } catch (e) {
      return null;
    }
  }

  function syncHeaderFsButton(engine) {
    try {
      const btn = ensureHeaderFsButton();
      if (!btn) return;

      const isMonaco = (String(engine || '').toLowerCase() === 'monaco');
      const cm = getSharedEditor();
      const hasToolbar = !!(cm && cm._xkeenToolbarEl);

      // Show header button only when Monaco is active AND no CM toolbar exists.
      btn.style.display = (isMonaco && !hasToolbar) ? '' : 'none';
    } catch (e) {}
  }


  function ensureMonacoHost() {
    let host = $(IDS.monacoHost);
    if (host) return host;

    const ta = $(IDS.textarea);
    if (!ta || !ta.parentNode) return null;

    host = document.createElement('div');
    host.id = IDS.monacoHost;
    host.className = 'xk-monaco-editor hidden';

    try { ta.parentNode.insertBefore(host, ta); } catch (e) {
      try { ta.parentNode.appendChild(host); } catch (e2) {}
    }
    return host;
  }

  async function ensureMonacoEditor() {
    if (_monaco) return _monaco;

    const host = ensureMonacoHost();
    if (!host) return null;

    const runtime = await ensureEditorRuntime('monaco');
    if (!runtime || typeof runtime.create !== 'function') return null;

    // initial value from CodeMirror/textarea
    let value = '';
    try { if (_cm && _cm.getValue) value = String(_cm.getValue() || ''); } catch (e) {}
    if (!value) {
      try {
        const ta = $(IDS.textarea);
        if (ta) value = String(ta.value || '');
      } catch (e2) {}
    }

    try {
      _monaco = await runtime.create(host, {
        language: 'yaml',
        value,
        tabSize: 2,
        insertSpaces: true,
        wordWrap: 'on',
        yamlAssist: getMihomoYamlAssistOptions(),
        snippetProvider: getMihomoSnippetProvider(),
        quickFixProvider: getMihomoQuickFixProvider(),
      });
      if (!_monaco) return null;

      // Dirty tracking (user edits only).
      try {
        if (!_monacoDirtyDisposable && typeof _monaco.onDidChangeModelContent === 'function') {
          _monacoDirtyDisposable = _monaco.onDidChangeModelContent(() => {
            if (!_suppressDirty) _editorDirty = true;
            scheduleMihomoSchemaValidation();
          });
        }
      } catch (e) {}

      try { ensureMihomoDiffScopeRegistered(); } catch (e) {}
      try { tagMihomoEditorWithDiffScope(_monaco); } catch (e) {}

      try {
        const helper = getEngineHelper();
        _monacoFacade = (helper && typeof helper.fromMonaco === 'function') ? helper.fromMonaco(_monaco) : null;
      } catch (e) {
        _monacoFacade = null;
      }
      return _monaco;
    } catch (e) {
      try { console.error(e); } catch (e2) {}
      return null;
    }
  }

  function showCodeMirror(show) {
    const cm = getSharedEditor();
    const w = cmWrapper(cm);
    const ta = $(IDS.textarea);

    if (w) {
      if (show) showNode(w);
      else hideNode(w);
      if (show) {
        try { if (cm && cm.refresh) cm.refresh(); } catch (e) {}
      }
      return;
    }

    if (ta) {
      if (show) showNode(ta);
      else hideNode(ta);
    }
  }

  function showMonaco(show) {
    const host = ensureMonacoHost();
    if (!host) return;

    if (show) showNode(host);
    else hideNode(host);

    if (show && _monaco && typeof _monaco.layout === 'function') {
      try {
        const runtime = getEditorRuntime('monaco');
        if (runtime && typeof runtime.layoutOnVisible === 'function') runtime.layoutOnVisible(_monaco, host);
        else _monaco.layout();
      } catch (e) {}
      try { setTimeout(() => { try { _monaco.layout(); } catch (e2) {} }, 0); } catch (e3) {}
    }
  }

  // ------------------------ fullscreen (CodeMirror + Monaco) ------------------------

  // CodeMirror toolbar is attached near the CodeMirror wrapper. When we reuse it in Monaco mode
  // (to keep UI consistent), it must sit above the Monaco host instead of ending up under it.
  function repositionCmToolbarForEngine(engine) {
    try {
      const cm = getSharedEditor();
      const bar = cm && cm._xkeenToolbarEl;
      if (!bar || !bar.parentNode) return;

      // Prefer placing the toolbar into the dedicated host in the topbar.
      // This keeps the layout tight (no extra vertical gaps) and matches Routing Xray UX.
      const hostSlot = document.getElementById('mihomo-toolbar-host');
      if (hostSlot) {
        if (!hostSlot.contains(bar) && !(bar.__xkeenFullscreenPortal && bar.__xkeenFullscreenPortal.active)) {
          hostSlot.appendChild(bar);
        }
        try { bar.classList.add('xk-toolbar-in-host'); } catch (e) {}
        return;
      }

      const isMonaco = (String(engine || '').toLowerCase() === 'monaco');

      if (isMonaco) {
        const host = ensureMonacoHost();
        if (!host || !host.parentNode) return;
        // Place the toolbar right above Monaco host (top-right above the editor).
        if (bar.nextSibling !== host) host.parentNode.insertBefore(bar, host);
        return;
      }

      const w = cmWrapper(cm);
      if (!w || !w.parentNode) return;
      // Restore the toolbar above CodeMirror wrapper.
      if (bar.nextSibling !== w) w.parentNode.insertBefore(bar, w);
    } catch (e) {}
  }

  function _syncToolbarFsClass(isFs) {
    try {
      const cm = getSharedEditor();
      if (cm && cm._xkeenToolbarEl) {
        if (typeof window.xkeenPortalEditorToolbarForFullscreen === 'function') {
          window.xkeenPortalEditorToolbarForFullscreen(
            cm._xkeenToolbarEl,
            !!isFs,
            document.getElementById('mihomo-toolbar-host'),
          );
        }
        cm._xkeenToolbarEl.classList.toggle('is-fullscreen', !!isFs);
      }
    } catch (e) {}
  }

  function syncToolbarForEngine(engine) {
    try {
      const cm = getSharedEditor();
      if (!cm || !cm._xkeenToolbarEl || !cm._xkeenToolbarEl.querySelectorAll) return;
      const bar = cm._xkeenToolbarEl;
      const isMonaco = (String(engine || '').toLowerCase() === 'monaco');

      // Keep the toolbar container visible so layout doesn't jump.
      bar.style.display = '';

      const btns = bar.querySelectorAll('button.xkeen-cm-tool');

      // Prefer the real CodeMirror fullscreen action when it exists; otherwise fall back to fs_any.
      let hasFs = false;
      (btns || []).forEach((btn) => {
        try {
          const id = (btn.dataset && btn.dataset.actionId) ? String(btn.dataset.actionId) : '';
          if (id === 'fs') hasFs = true;
        } catch (e) {}
      });

      if (hasFs) {
        (btns || []).forEach((btn) => {
          try {
            const id = (btn.dataset && btn.dataset.actionId) ? String(btn.dataset.actionId) : '';
            if (id === 'fs_any') btn.remove();
          } catch (e) {}
        });
      }

      (btns || []).forEach((btn) => {
        const id = (btn.dataset && btn.dataset.actionId) ? String(btn.dataset.actionId) : '';
        const isFs = (id === 'fs');
        const isFsAny = (id === 'fs_any');
        const isCompare = (id === 'compare');

        if (isMonaco) {
          // In Monaco mode show compare + one fullscreen button:
          // fs (preferred) or fs_any.
          if (isCompare) {
            btn.style.display = '';
          } else {
            btn.style.display = hasFs ? (isFs ? '' : 'none') : (isFsAny ? '' : 'none');
          }
        } else {
          // In CodeMirror mode hide the fallback button to avoid duplicates.
          btn.style.display = isFsAny ? 'none' : '';
        }
      });
    } catch (e) {}
  }


  function isMonacoFullscreen() {
    try {
      const host = ensureMonacoHost();
      return !!(host && host.classList && host.classList.contains('is-fullscreen'));
    } catch (e) {}
    return false;
  }

  function setMonacoFullscreen(on) {
    const host = ensureMonacoHost();
    if (!host) return;
    const enabled = !!on;

    // Some containers use transforms; position:fixed would become relative to that ancestor.
    // To guarantee true fullscreen, portal the host to <body> while fullscreen is active.
    const st = host.__xkFs || (host.__xkFs = { on: false, placeholder: null, parent: null, next: null });

    if (enabled) {
      if (!st.on) {
        st.on = true;
        try {
          st.parent = host.parentNode;
          st.next = host.nextSibling;
          st.placeholder = document.createComment('xk-monaco-fs');
          if (st.parent) st.parent.insertBefore(st.placeholder, st.next);
        } catch (e) {}
        try { document.body.appendChild(host); } catch (e) {}
      }

      try { host.classList.add('is-fullscreen'); } catch (e) {}
      try { document.body.classList.add('xk-no-scroll'); } catch (e) {}
    } else {
      try { host.classList.remove('is-fullscreen'); } catch (e) {}
      try { document.body.classList.remove('xk-no-scroll'); } catch (e) {}

      if (st.on) {
        st.on = false;
        try {
          if (st.placeholder && st.placeholder.parentNode) {
            st.placeholder.parentNode.replaceChild(host, st.placeholder);
          } else if (st.parent) {
            st.parent.insertBefore(host, st.next || null);
          }
        } catch (e) {}
        st.placeholder = null;
        st.parent = null;
        st.next = null;
      }
    }

    // Keep toolbar visible above fullscreen editor (and re-apply after CM toolbar sync).
    try { _syncToolbarFsClass(enabled); } catch (e) {}
    try { setTimeout(() => { try { _syncToolbarFsClass(enabled); } catch (e2) {} }, 0); } catch (e3) {}

    try { if (_monaco && typeof _monaco.layout === 'function') _monaco.layout(); } catch (e) {}
    try { setTimeout(() => { try { if (_monaco && typeof _monaco.layout === 'function') _monaco.layout(); } catch (e2) {} }, 0); } catch (e3) {}
    try { if (_monaco && typeof _monaco.focus === 'function') _monaco.focus(); } catch (e) {}
  }

  function wireMonacoFullscreenOnce() {
    if (_monacoFsWired) return;
    _monacoFsWired = true;

    document.addEventListener('keydown', (e) => {
      try {
        if (!e || e.key !== 'Escape') return;
        if (_engine !== 'monaco') return;
        if (!isMonacoFullscreen()) return;
        if (e.defaultPrevented || document.querySelector('.modal:not(.hidden)') || (CSS.supports('selector(select:open)') && document.querySelector('select:open'))) return;
        setMonacoFullscreen(false);
      } catch (err) {}
    }, true);
  }

  function toggleEditorFullscreen(cm) {
    if (_engine === 'monaco') {
      try { wireMonacoFullscreenOnce(); } catch (e) {}
      setMonacoFullscreen(!isMonacoFullscreen());
      return;
    }

    const ed = cm || _cm;
    try {
      const actions = getEditorActions();
      if (actions && typeof actions.toggleFullscreen === 'function' && actions.toggleFullscreen(ed)) return;
    } catch (e) {}
    try {
      if (ed && typeof ed.getOption === 'function' && typeof ed.setOption === 'function') ed.setOption('fullScreen', !ed.getOption('fullScreen'));
    } catch (e) {}
  }

  function setEngineSelectValue(engine) {
    const sel = $(IDS.engineSelect);
    if (!sel) return;
    try { sel.value = normalizeEngine(engine); } catch (e) {}
  }

  async function resolvePreferredEngine() {
    let engine = 'codemirror';
    const ee = getEngineHelper();
    try {
      if (ee && typeof ee.ensureLoaded === 'function') engine = normalizeEngine(await ee.ensureLoaded());
      else if (ee && typeof ee.get === 'function') engine = normalizeEngine(ee.get());
    } catch (e) {
      try { engine = normalizeEngine(ee && ee.get ? ee.get() : 'codemirror'); } catch (e2) { engine = 'codemirror'; }
    }
    return engine;
  }

  async function switchEngine(nextEngine, opts) {
    const next = normalizeEngine(nextEngine);
    if (!next) return _engine;
    if (next === _engine && !(opts && opts.force)) return _engine;

    const preservedView = captureCurrentViewState();
    _engineSyncing = true;
    try {
      try { clearYamlErrorMarker(); } catch (e) {}

      if (next === 'monaco') {
        // If CodeMirror was in fullscreen, exit it first to avoid CSS/layout glitches.
        try {
          const cm = getSharedEditor();
          const actions = getEditorActions();
          if (actions && typeof actions.setFullscreen === 'function') actions.setFullscreen(cm, false);
          else if (cm && cm.getOption && cm.setOption && cm.getOption('fullScreen')) cm.setOption('fullScreen', false);
        } catch (e0) {}

        const ed = await ensureMonacoEditor();
        if (!ed) {
          // Fallback to CodeMirror and persist it to global helper (best-effort).
          try {
            const ee = getEngineHelper();
            if (ee && typeof ee.set === 'function') ee.set('codemirror');
          } catch (e2) {}
          showMonaco(false);
          showCodeMirror(true);
          showCmToolbar(true);
          try { syncToolbarForEngine('codemirror'); } catch (e) {}
          try { syncHeaderFsButton('codemirror'); } catch (e) {}
          _engine = 'codemirror';
          return _engine;
        }

        // Sync text from CodeMirror to Monaco on entry.
        try {
          const cm = getSharedEditor();
          const v = (cm && cm.getValue) ? String(cm.getValue() || '') : String(($(IDS.textarea) && $(IDS.textarea).value) || '');
          _suppressDirty = true;
          try { if (ed && ed.setValue) ed.setValue(v); } finally { _suppressDirty = false; }
        } catch (e3) {}

        showCodeMirror(false);
        // Keep toolbar visible in Monaco mode (only fullscreen button is shown).
        showCmToolbar(true);
        showMonaco(true);

        // Move CM toolbar above Monaco host so the fullscreen button is in the top-right corner.
        try { repositionCmToolbarForEngine('monaco'); } catch (e) {}

        try { syncToolbarForEngine('monaco'); } catch (e) {}
        try { syncHeaderFsButton('monaco'); } catch (e) {}
        try { wireMonacoFullscreenOnce(); } catch (e) {}

        _engine = 'monaco';
        try { if (preservedView) restoreCurrentViewState(preservedView); } catch (e5a) {}
        try { bindViewStateTracking(); } catch (e5b) {}
        scheduleMihomoSchemaValidation({ immediate: true });
        try { if (_monacoFacade && _monacoFacade.focus) _monacoFacade.focus(); else if (_monaco && _monaco.focus) _monaco.focus(); } catch (e4) {}
        return _engine;
      }

      // Switch to CodeMirror (sync text back from Monaco).
      // If Monaco is fullscreen, exit it before hiding to avoid leaving body scroll locked.
      try { if (isMonacoFullscreen()) setMonacoFullscreen(false); } catch (e0) {}
      try {
        const cm = ensureEditor();
        _suppressDirty = true;
        try {
          if (_monaco && cm && cm.setValue) cm.setValue(String(_monaco.getValue() || ''));
        } finally {
          _suppressDirty = false;
        }
      } catch (e5) {}

      showMonaco(false);
      showCodeMirror(true);
      showCmToolbar(true);

      // Restore CM toolbar position above the CodeMirror wrapper.
      try { repositionCmToolbarForEngine('codemirror'); } catch (e) {}

      try { syncToolbarForEngine('codemirror'); } catch (e) {}

      _engine = 'codemirror';
      try { if (preservedView) restoreCurrentViewState(preservedView); } catch (e6a) {}
      try { bindViewStateTracking(); } catch (e6b) {}
      scheduleMihomoSchemaValidation({ immediate: true });
      try {
        const cm = getSharedEditor();
        if (cm && cm.focus) cm.focus();
      } catch (e6) {}
      return _engine;
    } finally {
      _engineSyncing = false;
    }
  }

  function initEngineToggle() {
    const sel = $(IDS.engineSelect);
    if (!sel) return;
    if (sel.dataset && sel.dataset.xkWired === '1') return;

    // Initial value from settings/local fallback (async, non-blocking).
    (async () => {
      try {
        const pref = await resolvePreferredEngine();
        setEngineSelectValue(pref);
        await switchEngine(pref, { force: false });
      } catch (e) {}
    })();

    sel.addEventListener('change', async () => {
      const next = normalizeEngine(sel.value);
      _engineTouched = true;
      try {
        await switchEngine(next, { force: false });

        const ee = getEngineHelper();
        if (ee && typeof ee.set === 'function') {
          try { await ee.set(next); } catch (e) {}
        }
      } finally {
        try { setTimeout(() => { _engineTouched = false; }, 0); } catch (e) { _engineTouched = false; }
      }
    });

    if (sel.dataset) sel.dataset.xkWired = '1';

    // Keep in sync with other editors when preference changes globally.
    const ee = getEngineHelper();
    const onGlobal = (detail) => {
      try {
        if (_engineTouched) return;
        const eng = normalizeEngine(detail && detail.engine);
        if (!eng) return;
        try { if (sel.value !== eng) sel.value = eng; } catch (e) {}
        if (eng !== _engine) {
          switchEngine(eng, { force: false }).catch(() => {});
        }
      } catch (e) {}
    };

    try {
      if (ee && typeof ee.onChange === 'function') {
        ee.onChange(onGlobal);
      } else {
        document.addEventListener('xkeen-editor-engine-change', (ev) => {
          onGlobal(ev && ev.detail ? ev.detail : {});
        });
      }
    } catch (e) {}
  }


  function ensureEditor() {
    const ta = $(IDS.textarea);
    if (!ta) return null;

    const runtime = getEditorRuntime('codemirror');
    const preferCm6 = isCm6Runtime(runtime);

    if (_cm) {
      if (!preferCm6 || isCm6Editor(_cm)) return _cm;
      try { disposeCodeMirrorEditor(_cm); } catch (e) {}
      _cm = null;
    }
    const cached = getSharedMihomoEditor();
    if (cached) {
      if (!preferCm6 || isCm6Editor(cached)) {
        _cm = cached;
        return _cm;
      }
      try { disposeCodeMirrorEditor(cached); } catch (e) {}
      clearSharedMihomoEditor(cached);
    }

    const extra = buildXkeenEditorCommonKeys();
    if (!runtime || typeof runtime.create !== 'function') return null;

    _cm = runtime.create(ta, {
      mode: 'yaml',
      theme: cmThemeFromPage(),
      lineNumbers: true,
      styleActiveLine: true,
      showIndentGuides: true,
      matchBrackets: true,
      autoCloseBrackets: true,
      showTrailingSpace: true,
      highlightSelectionMatches: true,
      rulers: [{ column: 120 }],
      lineWrapping: true,
      foldGutter: true,
      gutters: ['CodeMirror-linenumbers', 'CodeMirror-foldgutter'],
      tabSize: 2,
      indentUnit: 2,
      indentWithTabs: false,
      extraKeys: Object.assign({}, extra, {
        'Ctrl-S': () => { MP.saveConfig(); },
        'Cmd-S': () => { MP.saveConfig(); },
        'Ctrl-F': 'findPersistent',
        'Cmd-F': 'findPersistent',
        'Ctrl-G': 'findNext',
        'Cmd-G': 'findNext',
        'Shift-Ctrl-G': 'findPrev',
        'Shift-Cmd-G': 'findPrev',
        'Ctrl-H': 'replace',
        'Shift-Ctrl-H': 'replaceAll',
      }),
      viewportMargin: 30,
      yamlAssist: getMihomoYamlAssistOptions(),
      snippetProvider: getMihomoSnippetProvider(),
      quickFixProvider: getMihomoQuickFixProvider(),
    });

    try {
      _cm.getWrapperElement().classList.add('xkeen-cm');
    } catch (e) {}

    setSharedMihomoEditor(_cm);

    // Dirty tracking (user edits only).
    try {
      if (!_cm._xkeenDirtyWired) {
        _cm.on('change', () => {
          if (!_suppressDirty) _editorDirty = true;
          scheduleMihomoSchemaValidation();
        });
        _cm._xkeenDirtyWired = true;
      }
    } catch (e) {}

    try { ensureMihomoDiffScopeRegistered(); } catch (e) {}
    try { tagMihomoEditorWithDiffScope(_cm); } catch (e) {}

    try {
      const baseItems = getXkeenEditorToolbarDefaultItems();
      const miniItems = getXkeenEditorToolbarMiniItems();
      if (baseItems.length || miniItems.length) {
        // IMPORTANT:
        // attachXkeenEditorToolbar(cm, items) expects an items list.
        // If called without it, it creates an empty toolbar (no buttons),
        // which выглядит как "тулбар пропал".
        const sourceItems = baseItems.length ? baseItems : miniItems;
        const icons = getXkeenEditorToolbarIcons();

        // Replace fullscreen action: in this card it must work for the active engine.
        const items = [];
        sourceItems.forEach((it) => {
          if (it && it.id === 'fs') {
            items.push(Object.assign({}, it, { onClick: (cm) => toggleEditorFullscreen(cm) }));
            return;
          }
          items.push(it);
        });
        // Fallback fullscreen button for Monaco only when the shared toolbar has no real fs action.
        try {
          if (icons.fullscreen && !items.some((it) => it && (it.id === 'fs' || it.id === 'fs_any'))) {
            items.push({
              id: 'fs_any',
              svg: icons.fullscreen,
              label: 'Фулскрин',
              fallbackHint: 'F11 / Esc',
              onClick: () => toggleEditorFullscreen(_cm),
            });
          }
        } catch (e) {}

        attachXkeenEditorToolbar(_cm, items);
        // Keep the toolbar in the compact topbar host (if present).
        try { repositionCmToolbarForEngine(_engine); } catch (e) {}
        try { syncToolbarForEngine(_engine); } catch (e) {}
        try { syncHeaderFsButton(_engine); } catch (e) {}
      }
    } catch (e) {}

    return _cm;
  }

  function getEditorText() {
    try {
      if (_engine === 'monaco' && _monaco) return String(_monaco.getValue() || '');
    } catch (e) {}
    const cm = getSharedEditor();
    if (cm && cm.getValue) return String(cm.getValue() || '');
    const ta = $(IDS.textarea);
    return ta ? String(ta.value || '') : '';
  }

  // Set text into all known backends so switching engines stays lossless.
  function setEditorText(text) {
    const v = String(text ?? '');
    const cm = getSharedEditor();
    try { if (cm && cm.setValue) cm.setValue(v); } catch (e) {}
    try { if (_monaco && _monaco.setValue) _monaco.setValue(v); } catch (e) {}
    try {
      const ta = $(IDS.textarea);
      if (ta) ta.value = v;
    } catch (e) {}
  }

  function setEditorTextClean(text) {
    _suppressDirty = true;
    try { setEditorText(text); } finally { _suppressDirty = false; }
    _editorDirty = false;
    _diffBaselineText = String(text ?? '');
    scheduleMihomoSchemaValidation({ immediate: true, text: String(text ?? '') });
  }

  async function _diffReloadMihomoFromDisk() {
    const res = await fetch('/api/mihomo-config', { cache: 'no-store' });
    let payload = null;
    try { payload = await res.json(); } catch (e) {}
    if (!res.ok || !payload || payload.ok === false) {
      const err = (payload && payload.error) || ('mihomo reload: HTTP ' + res.status);
      throw new Error(err);
    }
    return String(payload.content || '');
  }

  // The diff viewer is loaded on its first use, after this code has
  // started, so the scope is registered when the viewer announces itself.
  document.addEventListener('xkeen:diff-engine-ready', () => {
    try { ensureMihomoDiffScopeRegistered(); } catch (e) {}
  });

  function ensureMihomoDiffScopeRegistered() {
    if (_diffScopeRegistered) return true;
    const diff = getXkeenDiffApi();
    if (!diff || typeof diff.registerScope !== 'function') return false;
    try {
      diff.registerScope({
        scope: 'mihomo',
        label: 'Mihomo config.yaml',
        language: 'yaml',
        getCurrent: () => {
          try { return getEditorText(); } catch (e) { return ''; }
        },
        getBaseline: () => String(_diffBaselineText || ''),
        reloadFromDisk: () => _diffReloadMihomoFromDisk(),
        applyText: (newText) => {
          try { setEditorText(String(newText == null ? '' : newText)); } catch (e) {}
        },
        applyTextToSide: (_side, newText) => {
          try { setEditorText(String(newText == null ? '' : newText)); } catch (e) {}
        },
        save: () => MP.saveConfig(),
      });
      _diffScopeRegistered = true;
      return true;
    } catch (e) {}
    return false;
  }

  function tagMihomoEditorWithDiffScope(editor) {
    if (!editor) return;
    try {
      const actions = getXkeenEditorActionsApi();
      if (actions && typeof actions.setDiffScope === 'function') {
        actions.setDiffScope(editor, 'mihomo');
        return;
      }
    } catch (e) {}
    try { editor._xkeenDiffScope = 'mihomo'; } catch (e2) {}
  }

  function markEditorClean(savedText) {
    if (savedText !== undefined) _diffBaselineText = String(savedText);
    _editorDirty = false;
  }

  function normalizeEditorText(text) {
    return String(text ?? '').replace(/\r\n?/g, '\n');
  }

  function isEditorDirty() {
    // CodeMirror/Monaco can emit a change event when the other editor engine
    // is synchronised programmatically. The event alone is not proof of a
    // user edit. Compare the visible text with the last loaded/saved snapshot
    // and ignore only line-ending normalisation performed by the editor.
    try {
      return normalizeEditorText(getEditorText()) !== normalizeEditorText(_diffBaselineText);
    } catch (e) {}
    return !!_editorDirty;
  }

  function getActiveEditorFacade() {
    if (_engine === 'monaco' && _monacoFacade) return _monacoFacade;

    const helper = getEngineHelper();
    const cm = getSharedEditor();
    if (cm) {
      const runtime = getEditorRuntime('codemirror');
      if (runtime && typeof runtime.toFacade === 'function') {
        try {
          return runtime.toFacade(cm, {
            layout: () => {
              try { if (cm.layout) cm.layout(); else if (cm.refresh) cm.refresh(); } catch (e) {}
            },
          });
        } catch (e) {}
      }
      if (helper && typeof helper.fromCodeMirror === 'function') {
        try {
          return helper.fromCodeMirror(cm, {
            layout: () => {
              try { if (cm.layout) cm.layout(); else if (cm.refresh) cm.refresh(); } catch (e) {}
            },
          });
        } catch (e) {}
      }
    }

    const ta = $(IDS.textarea);
    if (ta && helper && typeof helper.fromTextarea === 'function') {
      try { return helper.fromTextarea(ta, { kind: 'codemirror' }); } catch (e) {}
    }

    return null;
  }

  function getViewStateStore() {
    if (_viewStateStore) return _viewStateStore;
    const helper = getEngineHelper();
    if (!helper || typeof helper.createViewStateStore !== 'function') return null;
    try {
      _viewStateStore = helper.createViewStateStore({
        buildKey: () => 'xkeen.mihomo.panel.viewstate.v1::config',
      });
    } catch (e) {
      _viewStateStore = null;
    }
    return _viewStateStore;
  }

  function captureCurrentViewState() {
    const store = getViewStateStore();
    if (!store || typeof store.capture !== 'function') return null;
    return store.capture({
      engine: _engine,
      facade: getActiveEditorFacade(),
      textarea: $(IDS.textarea),
      capture: () => {
        const fac = getActiveEditorFacade();
        if (fac && typeof fac.saveViewState === 'function') {
          return fac.saveViewState({ memoryOnly: true });
        }
        return null;
      },
    });
  }

  function loadSavedViewState(engine) {
    const store = getViewStateStore();
    if (!store || typeof store.load !== 'function') return null;
    return store.load({ ctx: 'config', engine: engine || _engine });
  }

  function restoreCurrentViewState(view) {
    const store = getViewStateStore();
    if (!store || typeof store.restore !== 'function') return false;
    return !!store.restore({
      ctx: 'config',
      engine: _engine,
      facade: getActiveEditorFacade(),
      textarea: $(IDS.textarea),
      view,
    });
  }

  function saveCurrentViewState(opts) {
    const store = getViewStateStore();
    if (!store || typeof store.save !== 'function') return null;
    return store.save({
      ctx: 'config',
      engine: (opts && opts.engine) || _engine,
      view: (opts && typeof opts.view !== 'undefined') ? opts.view : captureCurrentViewState(),
    });
  }

  function bindViewStateTracking() {
    const store = getViewStateStore();
    if (!store || typeof store.bind !== 'function') return;
    store.bind({
      ctx: 'config',
      engine: _engine,
      monaco: _engine === 'monaco' ? _monaco : null,
      codemirror: _engine === 'codemirror' ? getSharedEditor() : null,
      textarea: $(IDS.textarea),
      waitMs: 180,
      capture: () => captureCurrentViewState(),
    });
  }

  function clearMihomoSchemaDiagnostics() {
    try {
      const cm = getSharedEditor();
      if (cm && typeof cm.clearDiagnostics === 'function') cm.clearDiagnostics();
    } catch (e) {}
    try {
      const monaco = getMonacoApi();
      const model = _monaco && typeof _monaco.getModel === 'function' ? _monaco.getModel() : null;
      if (monaco && monaco.editor && typeof monaco.editor.setModelMarkers === 'function' && model) {
        monaco.editor.setModelMarkers(model, 'xkeen-mihomo-schema', []);
      }
    } catch (e) {}
  }

  function applyMihomoSchemaDiagnostics(result) {
    const diagnostics = result && Array.isArray(result.diagnostics) ? result.diagnostics : [];
    const firstLine = result && Number.isFinite(result.line) ? Math.max(0, Number(result.line) - 1) : null;
    const cm = getSharedEditor();

    try {
      if (cm && typeof cm.setDiagnostics === 'function') {
        cm.setDiagnostics(diagnostics);
      } else if (cm && typeof cm.clearDiagnostics === 'function' && !diagnostics.length) {
        cm.clearDiagnostics();
      }
    } catch (e) {}

    try {
      const monaco = getMonacoApi();
      const model = _monaco && typeof _monaco.getModel === 'function' ? _monaco.getModel() : null;
      if (monaco && monaco.editor && typeof monaco.editor.setModelMarkers === 'function' && model) {
        const severity = monaco.MarkerSeverity || {};
        const markers = diagnostics.map((item) => {
          const line = Math.max(1, Number(item && item.line ? item.line : 1));
          const column = Math.max(1, Number(item && item.column ? item.column : 1));
          const length = Math.max(1, Number(item && item.length ? item.length : 1));
          const rawSev = item && typeof item.severity === 'string' ? item.severity : '';
          const mappedSeverity = rawSev === 'info' || rawSev === 'suggestion' || rawSev === 'hint'
            ? (severity.Info || severity.Hint || 2)
            : (rawSev === 'warning' ? (severity.Warning || 4) : (severity.Error || 8));
          const baseMessage = String((item && item.message) || 'Ошибка схемы');
          const hint = item && typeof item.hint === 'string' ? item.hint.trim() : '';
          const fullMessage = hint ? `${baseMessage}\nПодсказка: ${hint}` : baseMessage;
          return {
            startLineNumber: line,
            startColumn: column,
            endLineNumber: line,
            endColumn: column + length,
            severity: mappedSeverity,
            source: String((item && item.source) || 'mihomo-schema'),
            message: fullMessage,
          };
        });
        monaco.editor.setModelMarkers(model, 'xkeen-mihomo-schema', markers);
      }
    } catch (e) {}

    if (firstLine === null) {
      clearYamlErrorMarker();
      return;
    }
    if (_engine === 'codemirror' || !_monaco) {
      markYamlErrorLine(firstLine, { reveal: false });
    }
  }

  async function runMihomoSchemaValidation(opts) {
    const options = opts && typeof opts === 'object' ? opts : {};
    const text = Object.prototype.hasOwnProperty.call(options, 'text')
      ? String(options.text ?? '')
      : String(getEditorText() || '');

    if (isMihomoExpertModeEnabled()) {
      clearMihomoSchemaDiagnostics();
      clearYamlErrorMarker();
      updateMihomoSchemaBadge(null);
      updateMihomoYamlBadge({ ok: true, empty: true, summary: '' });
      return { ok: true, skipped: true, reason: 'expert-mode', diagnostics: [], summary: '' };
    }

    if (!text.trim()) {
      clearMihomoSchemaDiagnostics();
      clearYamlErrorMarker();
      updateMihomoYamlBadge({ ok: true, empty: true, summary: '' });
      const schemaState = _mihomoSchemaState && _mihomoSchemaState.schema
        ? { ok: true, spec: _mihomoSchemaState.spec, schema: _mihomoSchemaState.schema }
        : null;
      updateMihomoSchemaBadge(schemaState);
      return { ok: true, empty: true, diagnostics: [], summary: '' };
    }

    let schemaDoc = null;
    try {
      schemaDoc = await ensureMihomoSchemaDocument();
    } catch (e) {
      schemaDoc = { ok: false, reason: 'schema-load-failed', error: e, spec: null };
      updateMihomoSchemaBadge(schemaDoc);
    }

    let validator = null;
    try {
      validator = await loadMihomoYamlSchemaModule();
    } catch (e) {
      clearMihomoSchemaDiagnostics();
      clearYamlErrorMarker();
      updateMihomoYamlBadge({ ok: true, empty: true, summary: '' });
      return { ok: false, skipped: true, reason: 'validator-load-failed', diagnostics: [], summary: '' };
    }

    const validate = validator && typeof validator.validateYamlTextAgainstSchema === 'function'
      ? validator.validateYamlTextAgainstSchema
      : null;
    if (!validate) {
      clearMihomoSchemaDiagnostics();
      clearYamlErrorMarker();
      updateMihomoYamlBadge({ ok: true, empty: true, summary: '' });
      return { ok: false, skipped: true, reason: 'validator-missing', diagnostics: [], summary: '' };
    }

    const result = validate(text, (schemaDoc && schemaDoc.schema) || {}, { maxErrors: 24 }) || { ok: true, diagnostics: [], summary: '' };
    updateMihomoSchemaBadge(schemaDoc);
    updateMihomoYamlBadge(result);
    applyMihomoSchemaDiagnostics(result);
    return Object.assign({}, result, {
      schemaReady: !!(schemaDoc && schemaDoc.ok && schemaDoc.schema),
    });
  }

  function scheduleMihomoSchemaValidation(opts) {
    const options = opts && typeof opts === 'object' ? opts : {};
    if (_mihomoSchemaValidationTimer) {
      try { clearTimeout(_mihomoSchemaValidationTimer); } catch (e) {}
      _mihomoSchemaValidationTimer = null;
    }
    if (options.immediate) {
      return Promise.resolve(runMihomoSchemaValidation(options)).catch(() => null);
    }
    _mihomoSchemaValidationTimer = setTimeout(() => {
      _mihomoSchemaValidationTimer = null;
      void runMihomoSchemaValidation(options).catch(() => null);
    }, 180);
    return null;
  }

  function wireMihomoUiSettingsSyncOnce() {
    if (_mihomoUiSettingsSyncWired) return;
    _mihomoUiSettingsSyncWired = true;
    try {
      const settingsApi = getUiSettingsApi();
      if (!settingsApi || typeof settingsApi.subscribe !== 'function') return;
      settingsApi.subscribe(() => {
        try { syncToolbarForEngine(_engine); } catch (e) {}
        try { syncHeaderFsButton(_engine); } catch (e2) {}
        try { scheduleMihomoSchemaValidation({ immediate: true }); } catch (e3) {}
      });
    } catch (e) {}
  }

  function clearYamlErrorMarker() {
    const cm = getSharedEditor();
    if (!cm) {
      _yamlErrorLine = null;
      _yamlErrorLineHandle = null;
      return;
    }
    try {
      if (_yamlErrorLineHandle) {
        cm.removeLineClass(_yamlErrorLineHandle, 'background', 'cm-error-line');
      } else if (typeof _yamlErrorLine === 'number') {
        cm.removeLineClass(_yamlErrorLine, 'background', 'cm-error-line');
      }
    } catch (e) {}
    _yamlErrorLine = null;
    _yamlErrorLineHandle = null;
  }

  function markYamlErrorLine(line0, opts) {
    const options = opts && typeof opts === 'object' ? opts : {};
    const shouldReveal = options.reveal !== false;
    // Always clear previous marker in CodeMirror.
    clearYamlErrorMarker();
    if (typeof line0 !== 'number' || line0 < 0) return;

    // Monaco: best-effort focus on the line (no background marker for now).
    if (_engine === 'monaco' && _monaco && shouldReveal) {
      try {
        const line1 = Math.max(1, line0 + 1);
        if (_monaco.revealLineInCenter) _monaco.revealLineInCenter(line1);
        if (_monaco.setPosition) _monaco.setPosition({ lineNumber: line1, column: 1 });
        if (_monaco.focus) _monaco.focus();
        return;
      } catch (e) {}
    }

    // CodeMirror marker (background highlight + scroll).
    const cm = getSharedEditor();
    if (!cm) return;

    try {
      _yamlErrorLine = line0;
      _yamlErrorLineHandle = cm.addLineClass(line0, 'background', 'cm-error-line');
      if (shouldReveal && cm.scrollIntoView) cm.scrollIntoView({ line: line0, ch: 0 }, 200);
    } catch (e) {}
  }

  function extractYamlLineCol(textOrLog) {
    const s = String(textOrLog ?? '');
    // Common patterns:
    //  - "yaml: line 12: ..."
    //  - "line 12, column 3"
    //  - "line 12: column 3"
    //  - "line 12:3"
    let m = /line\s+(\d+)\s*(?:[:,]\s*column\s*(\d+))?/i.exec(s);
    if (m) {
      const line = parseInt(m[1], 10);
      const col = m[2] ? parseInt(m[2], 10) : null;
      if (Number.isFinite(line)) return { line, col };
    }
    m = /line\s+(\d+)\s*,\s*col(?:umn)?\s*(\d+)/i.exec(s);
    if (m) {
      const line = parseInt(m[1], 10);
      const col = parseInt(m[2], 10);
      if (Number.isFinite(line)) return { line, col: Number.isFinite(col) ? col : null };
    }
    m = /line\s+(\d+)\s*:\s*(\d+)/i.exec(s);
    if (m) {
      const line = parseInt(m[1], 10);
      const col = parseInt(m[2], 10);
      if (Number.isFinite(line)) return { line, col: Number.isFinite(col) ? col : null };
    }
    return null;
  }


  function refreshEditorIfAny() {
    if (_configReloadPending) {
      void reloadFromDiskIfClean().catch(() => {});
    }

    // If Monaco is active, ensure layout (especially after tab/card open).
    if (_engine === 'monaco' && _monaco && typeof _monaco.layout === 'function') {
      try { _monaco.layout(); } catch (e) {}
      try { setTimeout(() => { try { _monaco.layout(); } catch (e2) {} }, 0); } catch (e3) {}
      return;
    }

    const cm = getSharedEditor();
    try {
      if (cm && cm.refresh) cm.refresh();
    } catch (e) {}
  }

  // Security assistants and panel switches update config.yaml on the server
  // while the editor remains mounted.  Keep the editor in sync immediately
  // (without requiring a hard reload), but never overwrite unsaved edits.
  function wireMihomoConfigChangeSyncOnce() {
    if (_mihomoConfigChangeSyncWired) return;
    _mihomoConfigChangeSyncWired = true;
    try {
      document.addEventListener('xkeen:mihomo-config-changed', () => {
        Promise.resolve(reloadFromDiskIfClean()).then((result) => {
          if (result?.skipped === 'dirty') {
            try { toast('config.yaml изменён автоматически. Несохранённые правки оставлены в редакторе.', 'warning'); } catch (e) {}
          }
        }).catch(() => {});
      });
    } catch (e) {}
  }


  function getMihomoCardToggles() {
    try {
      return Array.from(document.querySelectorAll('[data-xk-toggle="mihomo-card"]'));
    } catch (e) {
      return [];
    }
  }

  function syncMihomoCardToggleState(isOpen) {
    getMihomoCardToggles().forEach((header) => {
      try { header.setAttribute('aria-expanded', isOpen ? 'true' : 'false'); } catch (e) {}
    });
  }

  function wireMihomoCardToggle() {
    getMihomoCardToggles().forEach((header) => {
      if (!header || (header.dataset && header.dataset.xkToggleWired === '1')) return;
      const onToggle = (e) => {
        if (e) {
          if (e.type === 'keydown') {
            const key = String(e.key || '');
            if (key !== 'Enter' && key !== ' ') return;
          }
          e.preventDefault();
        }
        toggleMihomoCard();
      };
      header.addEventListener('click', onToggle);
      header.addEventListener('keydown', onToggle);
      if (header.dataset) header.dataset.xkToggleWired = '1';
    });
  }

  function wireValidationModal() {
    const modal = $(IDS.validationModal);
    if (!modal || (modal.dataset && modal.dataset.xkDismissWired === '1')) return;

    modal.addEventListener('click', (e) => {
      if (e && e.target === modal) hideValidationModal();
    });

    try {
      const dismissers = modal.querySelectorAll('[data-dismiss="mihomo-validation"]');
      dismissers.forEach((btn) => {
        if (!btn || (btn.dataset && btn.dataset.xkDismissWired === '1')) return;
        btn.addEventListener('click', (e) => {
          e.preventDefault();
          hideValidationModal();
        });
        if (btn.dataset) btn.dataset.xkDismissWired = '1';
      });
    } catch (e) {}

    try {
      const copyBtn = $(IDS.validationCopyBtn);
      if (copyBtn && (!copyBtn.dataset || copyBtn.dataset.xkCopyWired !== '1')) {
        copyBtn.addEventListener('click', async (e) => {
          e.preventDefault();
          await copyValidationDetails();
        });
        if (copyBtn.dataset) copyBtn.dataset.xkCopyWired = '1';
      }
    } catch (e) {}

    try {
      document.addEventListener('keydown', (e) => {
        try {
          if (!e || e.key !== 'Escape') return;
          const currentModal = $(IDS.validationModal);
          if (!currentModal || currentModal.classList.contains('hidden')) return;
          e.preventDefault();
          hideValidationModal();
        } catch (err) {}
      }, true);
    } catch (e) {}

    if (modal.dataset) modal.dataset.xkDismissWired = '1';
  }

  function toggleMihomoCard() {
    const body = $(IDS.body);
    const arrow = $(IDS.arrow);
    if (!body || !arrow) return;
    const willOpen = body.style.display === 'none';
    setDisclosureDisplay(body, getMihomoCardToggles()[0], willOpen);
    syncMihomoCardToggleState(willOpen);
    if (willOpen) refreshEditorIfAny();
  }

  function shouldAutoRestartAfterSave() {
    const cb = document.getElementById('global-autorestart-xkeen');
    return cb ? !!cb.checked : true;
  }

  function getCommandJobApi() {
    return getMihomoCommandJobApi();
  }

  async function clearSharedRestartLogUi() {
    try {
      const api = await getRestartLogFeatureApi();
      if (api && typeof api.prepareLiveStream === 'function') {
        api.prepareLiveStream({ clear: true, reveal: true });
        return;
      }
    } catch (e) {}
    try {
      const api = await getRestartLogFeatureApi();
      if (api && typeof api.reveal === 'function') {
        api.reveal();
      }
    } catch (e) {}
    try {
      const api = await getRestartLogFeatureApi();
      if (api && typeof api.setRaw === 'function') {
        api.setRaw('');
        return;
      }
    } catch (e) {}
    try {
      const api = await getRestartLogFeatureApi();
      if (api && typeof api.clear === 'function') {
        api.clear();
        return;
      }
    } catch (e) {}

    const els = [];
    try {
      document.querySelectorAll('[data-xk-restart-log="1"]').forEach((el) => {
        if (el) els.push(el);
      });
    } catch (e) {}
    try {
      const legacy = document.getElementById('restart-log');
      if (legacy && els.indexOf(legacy) === -1) els.push(legacy);
    } catch (e) {}
    els.forEach((el) => {
      try { el.dataset.rawText = ''; } catch (e) {}
      try { el.innerHTML = ''; } catch (e) {}
      try { el.scrollTop = 0; } catch (e) {}
    });
  }

  async function appendSharedRestartLog(chunk) {
    if (!chunk) return;
    try {
      const api = await getRestartLogFeatureApi();
      if (api && typeof api.append === 'function') {
        api.append(String(chunk));
        return;
      }
    } catch (e) {}

    const els = [];
    try {
      document.querySelectorAll('[data-xk-restart-log="1"]').forEach((el) => {
        if (el) els.push(el);
      });
    } catch (e) {}
    try {
      const legacy = document.getElementById('restart-log');
      if (legacy && els.indexOf(legacy) === -1) els.push(legacy);
    } catch (e) {}
    els.forEach((el) => {
      try {
        const prev = el.textContent || '';
        el.textContent = prev + String(chunk);
        el.scrollTop = el.scrollHeight;
      } catch (e) {}
    });
  }

  async function loadLiveConfigIntoEditor() {
    try {
      const res = await fetch('/api/mihomo-config', { cache: 'no-store' });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) {
        return {
          ok: false,
          error: (data && data.error) || 'Не удалось загрузить config.yaml.',
        };
      }

      const content = data.content || '';
      setEditorTextClean(content);
      _configReloadPending = false;
      try {
        const savedView = loadSavedViewState(_engine);
        if (savedView) restoreCurrentViewState(savedView);
      } catch (e) {}
      try { bindViewStateTracking(); } catch (e2) {}

      return { ok: true, content };
    } catch (e) {
      console.error(e);
      return { ok: false, error: 'Ошибка загрузки config.yaml.' };
    }
  }

  async function confirmDiscardDirtyEditorChanges(opts) {
    if (!isEditorDirty()) return true;

    const o = opts || {};
    const message = String(o.message || 'Несохранённые изменения в редакторе будут потеряны. Продолжить?');
    const danger = !Object.prototype.hasOwnProperty.call(o, 'danger') || !!o.danger;
    return !!(await confirmAction({
      title: String(o.title || 'Продолжить'),
      message,
      okText: String(o.okText || 'Продолжить'),
      cancelText: String(o.cancelText || 'Отмена'),
      danger,
    }, message));
  }

  // ---------- Core actions ----------

  // opts:
  //   - notify: boolean, show toast notifications (default: true)
  //
  // UX note:
  //   We intentionally DO NOT toast the "loading..." phase to avoid noisy double-toasts
  //   on page refresh / navigation. The status line is enough.
  MP.loadConfig = async function loadConfig(opts) {
    const notify = (opts && Object.prototype.hasOwnProperty.call(opts, 'notify')) ? !!opts.notify : true;
    try {
      setStatus('Загрузка config.yaml...', false, true);
      const res = await fetch('/api/mihomo-config');
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) {
        setStatus((data && data.error) || 'Не удалось загрузить config.yaml.', true, !notify);
        return false;
      }
      const content = data.content || '';
      setEditorTextClean(content);
      _configReloadPending = false;
      try {
        const savedView = loadSavedViewState(_engine);
        if (savedView) restoreCurrentViewState(savedView);
      } catch (e) {}
      try { bindViewStateTracking(); } catch (e2) {}
      setStatus('config.yaml загружен (' + content.length + ' байт).', false, !notify);
      try {
        if (typeof window.updateLastActivity === 'function') {
          const fp = getXkeenFilePath('mihomo', '/opt/etc/mihomo/config.yaml');
          window.updateLastActivity('loaded', 'mihomo', fp);
        }
      } catch (e) {}
      return true;
    } catch (e) {
      console.error(e);
      setStatus('Ошибка загрузки config.yaml.', true, !notify);
      return false;
    }
  };

  async function reloadFromDiskIfClean() {
    const textarea = $(IDS.textarea);
    const editorMounted = !!(textarea && (_engine === 'monaco' ? _monaco : getSharedEditor()));
    if (!editorMounted) {
      _configReloadPending = true;
      return { ok: false, skipped: 'not-mounted' };
    }
    if (isEditorDirty()) return { ok: false, skipped: 'dirty' };
    const result = await loadLiveConfigIntoEditor();
    if (result.ok) setStatus('config.yaml обновлён после автоматической настройки API.', false, true);
    return result;
  }

  async function markConfigChanged() {
    _configReloadPending = true;
    return reloadFromDiskIfClean();
  }


  async function saveEditorConfig(restart) {
    const content = String(getEditorText() || '');
    if (!content.trim()) { setStatus('config.yaml пустой, сохранять нечего.', true); return false; }
    const ops = getMihomoConfigOperations();
    let release;
    const buttons = [$(IDS.btnSave), $(IDS.btnSaveRestart)].filter(Boolean);
    try {
      release = ops.acquire();
      MP._restartJobRunning = restart;
      buttons.forEach(button => { button.disabled = true; });
      setStatus(restart ? 'Сохраняю config.yaml и запускаю перезапуск…' : 'Сохранение config.yaml…', false, true);
      const data = await ops.commit({ content, restart,
        url: restart ? '/api/mihomo-config?async=1' : '/api/mihomo-config' });
      if (normalizeEditorText(getEditorText()) === normalizeEditorText(content)) {
        markEditorClean();
        _diffBaselineText = content;
      }
      const registration = await ops.registerPending(content);
      ops.remember({ origin: 'editor', state: 'saved', saved: true, content,
        revision: data.revision, backup: data.backup, registration });
      try { setXkeenPageConfigValue('flags.mihomoConfigExists', true); } catch (_) {}
      if (restart) {
        ops.remember({ ...ops.operation, origin: 'editor', saved: true, content, revision: data.revision,
          backup: data.backup, jobId: data.restart_job_id || data.job_id, state: 'applying' });
        if (!ops.operation.jobId) throw new Error('Файл сохранён, но задание перезапуска не получено.');
        const result = await ops.monitor();
        if (result.state !== 'applied') {
          setStatus(`Файл сохранён. ${result.error || 'Применение не подтверждено.'}`, true);
          return false;
        }
      }
      setStatus(registration.failed ? 'Файл сохранён. Не всё автообновление зарегистрировано.' : 'config.yaml сохранён.', !!registration.failed);
      return true;
    } catch (error) {
      setStatus(error.message || 'Ошибка сохранения config.yaml.', true);
      return false;
    } finally {
      release?.();
      MP._restartJobRunning = false;
      buttons.forEach(button => { button.disabled = false; });
    }
  }

  MP.saveConfig = async function saveConfig() { return saveEditorConfig(shouldAutoRestartAfterSave()); };
  MP.saveAndRestart = async function saveAndRestart() { return saveEditorConfig(true); };

  MP.openZashboardUi = function openZashboardUi() {
    const url = window.location.protocol + '//' + window.location.host + '/mihomo_panel/ui/';
    try {
      window.open(url, '_blank', 'noopener,noreferrer');
    } catch (e) {
      window.location.href = url;
    }
  };



  MP.formatYamlFromEditor = async function formatYamlFromEditor() {
    const content = String(getEditorText() || '');
    if (!content.trim()) {
      setStatus('config.yaml пустой, форматировать нечего.', true);
      return false;
    }

    clearYamlErrorMarker();

    // Browser-side Prettier formatting (offline-capable via static/vendor).
    try {
      const formatters = await ensureFormattersReady();

      if (!formatters || typeof formatters.formatYaml !== 'function') {
        setStatus('Форматирование YAML недоступно (formatters не загружены).', true);
        return false;
      }

      // Avoid noisy "loading..." toast; keep only final result.
      setStatus('Форматирую YAML…', false, true);

      const r = await formatters.formatYaml(content);
      if (!r || !r.ok) {
        const err = (r && r.error) ? String(r.error) : 'unknown';
        const msg =
          (err === 'prettier_not_available')
            ? 'Аккуратное форматирование недоступно — YAML оставлен как есть.'
            : ('Ошибка форматирования YAML: ' + err);
        try {
          const lc = extractYamlLineCol(err);
          if (lc && Number.isFinite(lc.line)) markYamlErrorLine(Math.max(0, lc.line - 1));
        } catch (e2) {}
        setStatus(msg, true);
        return false;
      }

      // In case the underlying Prettier build returns a Promise (v3+),
      // normalize defensively.
      const out = String(await Promise.resolve(r.text ?? ''));
      if (out === content) {
        clearYamlErrorMarker();
        setStatus('YAML уже отформатирован.', false);
        return true;
      }

      setEditorText(out);
      clearYamlErrorMarker();
      bumpLastActivity('formatted');
      setStatus('YAML отформатирован.', false);
      return true;
    } catch (e) {
      console.error(e);
      setStatus('Ошибка форматирования YAML: ' + e, true);
      return false;
    }
  };

  // ---------- Validate modal ----------

  function formatValidationLogHtml(text) {
    if (!text) return '';
    const lines = String(text).replace(/\r\n/g, '\n').split('\n');
    return lines
      .map((line) => {
        const safe = ansiToXkeenHtml(line);
        let cls = 'log-line';
        if (/fatal|panic/i.test(line)) cls += ' log-fatal';
        else if (/error|\berr\b|err\[/i.test(line)) cls += ' log-error';
        else if (/warn/i.test(line)) cls += ' log-warn';
        else if (/info/i.test(line)) cls += ' log-info';
        else if (/debug/i.test(line)) cls += ' log-debug';
        return '<div class="' + cls + '">' + (safe || '&nbsp;') + '</div>';
      })
      .join('');
  }

  function uniqueStrings(items) {
    const seen = new Set();
    const out = [];
    (Array.isArray(items) ? items : [items]).forEach((item) => {
      const value = String(item ?? '').trim();
      if (!value || seen.has(value)) return;
      seen.add(value);
      out.push(value);
    });
    return out;
  }

  function firstMeaningfulValidationLine(text) {
    const lines = String(text ?? '')
      .replace(/\r\n/g, '\n')
      .split('\n')
      .map((line) => String(line || '').trim())
      .filter(Boolean);
    if (!lines.length) return '';

    const filtered = lines.filter((line) => {
      if (/^\$\s+/.test(line)) return false;
      if (/^---\s*STDERR\s*---$/i.test(line)) return false;
      if (/^\[exit code:/i.test(line)) return false;
      if (/^configuration file .* test failed$/i.test(line)) return false;
      return true;
    }).map((line) => extractMihomoValidationMessage(line)).filter(Boolean);
    if (!filtered.length) return '';

    const priority = filtered.find((line) => /error|fatal|panic|yaml:|failed|not found|unknown|missing|invalid|exception/i.test(line));
    return String(priority || filtered[0] || '').trim();
  }

  function extractValidationExitCode(text) {
    const m = /\[exit code:\s*(-?\d+)\]/i.exec(String(text ?? ''));
    if (!m) return null;
    const rc = parseInt(m[1], 10);
    return Number.isFinite(rc) ? rc : null;
  }

  function normalizeValidationKind(rawKind, ok) {
    const kind = String(rawKind || '').trim().toLowerCase();
    if (kind === 'success' || kind === 'warning' || kind === 'error' || kind === 'info') return kind;
    if (ok === true) return 'success';
    if (ok === false) return 'error';
    return 'info';
  }

  function setValidationSectionVisible(node, visible) {
    if (!node) return;
    node.style.display = visible ? '' : 'none';
  }

  function renderValidationExplainHtml(items) {
    const arr = uniqueStrings(items);
    if (!arr.length) return '';
    return (
      '<div class="xk-mihomo-validation-hint-list">' +
        arr.map((item) => (
          '<div class="xk-mihomo-validation-hint-item">' +
            '<span class="xk-mihomo-validation-hint-dot" aria-hidden="true"></span>' +
            '<span>' + escapeHtml(item) + '</span>' +
          '</div>'
        )).join('') +
      '</div>'
    );
  }

  function decodeValidationLogValue(value) {
    return String(value ?? '')
      .replace(/\\"/g, '"')
      .replace(/\\'/g, "'")
      .replace(/\\\\/g, '\\')
      .trim();
  }

  function extractMihomoValidationMessage(line) {
    const raw = String(line ?? '').trim();
    if (!raw) return '';
    const doubleQuoted = /\bmsg="((?:\\.|[^"\\])*)"/.exec(raw);
    if (doubleQuoted && doubleQuoted[1]) return decodeValidationLogValue(doubleQuoted[1]);
    const singleQuoted = /\bmsg='((?:\\.|[^'\\])*)'/.exec(raw);
    if (singleQuoted && singleQuoted[1]) return decodeValidationLogValue(singleQuoted[1]);
    return raw;
  }

  function humanizeValidationMessage(message, lineCol) {
    const text = extractMihomoValidationMessage(message);
    if (!text) return '';

    const lc = lineCol || extractYamlLineCol(text);
    const loc = lc && Number.isFinite(lc.line) ? (' в строке ' + lc.line) : '';
    const lower = text.toLowerCase();

    let headline = '';
    if (/mapping values are not allowed/.test(lower)) {
      headline = 'YAML: лишнее двоеточие, сломанный отступ или значение в неправильном месте';
    } else if (/could not find expected ':'/.test(lower)) {
      headline = 'YAML: не найдено ожидаемое двоеточие';
    } else if (/did not find expected key|did not find expected '-' indicator/.test(lower)) {
      headline = 'YAML: нарушена структура ключей или списка';
    } else if (/found character that cannot start any token/.test(lower)) {
      headline = 'YAML: недопустимый символ в конфиге';
    } else if (/bad indentation|indentation/.test(lower)) {
      headline = 'YAML: ошибка отступов';
    }

    if (!headline) return text;

    const original = text.replace(/^yaml:\s*/i, '').trim();
    return headline + loc + '. Оригинал: ' + original;
  }

  function buildValidationExplainItems(payload) {
    const sourceText = [
      payload && payload.error,
      payload && payload.hint,
      payload && payload.summary,
      payload && payload.log,
    ].filter(Boolean).join('\n');

    const items = [];
    if (payload && payload.hint) items.push(String(payload.hint));

    const lc = payload && payload.lineCol;
    if (lc && Number.isFinite(lc.line)) {
      items.push('Проверьте блок около строки ' + lc.line + '. Панель уже подсветила проблемную строку в редакторе.');
    }

    if (/could not find expected ':'|mapping values are not allowed|did not find expected key|did not find expected '-' indicator|found character that cannot start any token|bad indentation|indentation/i.test(sourceText)) {
      items.push('Похоже на синтаксис YAML: проверьте отступы пробелами, двоеточия, дефисы списков и кавычки рядом с указанной строкой.');
    }

    if (/cannot unmarshal|unknown field|field .* not found|invalid type|type mismatch|expected .* but found/i.test(sourceText)) {
      items.push('Структура секции не совпадает с форматом Mihomo: проверьте имена полей и типы значений в проблемном блоке.');
    }

    if (/proxy(?:-group)? .* not found|proxy group .* not found|rule provider .* not found|proxy provider .* not found|not found in proxies|not found in proxy-groups|group .* not found/i.test(sourceText)) {
      items.push('Одна из ссылок ведёт на отсутствующий proxy, proxy-group или provider. Проверьте имена без опечаток и дубликатов.');
    }

    if (/duplicate|already exists|already in use|bind|listen tcp|address already in use/i.test(sourceText)) {
      items.push('Проверьте конфликтующие имена, порты и listen-адреса: часть параметров может уже использоваться другим блоком или сервисом.');
    }

    if (/tls|certificate|reality|public key|private key|fingerprint|servername|short-id|shortid|client-fingerprint/i.test(sourceText)) {
      items.push('Если ошибка связана с прокси, перепроверьте TLS/Reality-поля: servername, fingerprint, public-key, short-id, alpn и transport settings.');
    }

    if (!items.length) {
      if (payload && payload.ok) {
        items.push('Mihomo не сообщил ошибок. При необходимости сверьтесь с полным логом проверки справа.');
      } else {
        items.push('Сверьтесь с первой строкой ошибки и полным логом справа: обычно Mihomo указывает либо проблемную строку YAML, либо неверную ссылку на proxy/group/provider.');
      }
    }

    return uniqueStrings(items);
  }

  function buildValidationMetaItems(payload) {
    const meta = [];
    const exitCode = payload ? payload.exitCode : null;
    const lineCol = payload ? payload.lineCol : null;
    if (payload && payload.source) meta.push({ label: 'Источник', value: String(payload.source) });
    if (payload && payload.action) meta.push({ label: 'Операция', value: String(payload.action) });
    meta.push({ label: 'Статус', value: payload && payload.ok ? 'Конфиг валиден' : 'Есть ошибка проверки' });
    if (typeof exitCode === 'number') meta.push({ label: 'Exit code', value: String(exitCode) });
    if (lineCol && Number.isFinite(lineCol.line)) {
      meta.push({
        label: 'Локация',
        value: 'строка ' + lineCol.line + (Number.isFinite(lineCol.col) ? (', столбец ' + lineCol.col) : ''),
      });
    }
    return meta;
  }

  function setValidationCopyStatus(text, isError) {
    const status = $(IDS.validationCopyStatus);
    if (!status) return;
    try {
      status.textContent = String(text || '');
      status.classList.toggle('is-error', !!isError);
      status.classList.toggle('is-visible', !!text);
    } catch (e) {}

    if (_validationCopyResetTimer) {
      try { clearTimeout(_validationCopyResetTimer); } catch (e) {}
      _validationCopyResetTimer = null;
    }
    if (text) {
      try {
        _validationCopyResetTimer = setTimeout(() => {
          try {
            status.textContent = '';
            status.classList.remove('is-error');
            status.classList.remove('is-visible');
          } catch (e) {}
          _validationCopyResetTimer = null;
        }, 2200);
      } catch (e) {}
    }
  }

  function buildValidationCopyText(payload) {
    const parts = [];
    const title = String((payload && payload.title) || 'Проверка конфигурации Mihomo').trim();
    const summary = String((payload && payload.summary) || '').trim();
    const explain = uniqueStrings(payload && payload.explain);
    const log = String((payload && payload.log) || '').trim();

    if (title) parts.push(title);
    if (summary) parts.push('', summary);
    if (explain.length) {
      parts.push('', 'Расшифровка:');
      explain.forEach((item) => parts.push('- ' + item));
    }
    const meta = buildValidationMetaItems(payload);
    if (meta.length) {
      parts.push('', 'Детали:');
      meta.forEach((item) => parts.push('- ' + item.label + ': ' + item.value));
    }
    if (log) parts.push('', 'Лог / детали:', log);
    return parts.join('\n');
  }

  async function copyValidationDetails() {
    const payload = _lastValidationPayload || {};
    const text = buildValidationCopyText(payload);
    if (!text.trim()) {
      setValidationCopyStatus('Нечего копировать.', true);
      try { toast('Нечего копировать.', true); } catch (e) {}
      return false;
    }

    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        const ta = document.createElement('textarea');
        ta.value = text;
        document.body.appendChild(ta);
        ta.select();
        document.execCommand('copy');
        document.body.removeChild(ta);
      }
      setValidationCopyStatus('Детали скопированы.', false);
      try { toast('Детали проверки скопированы.', false); } catch (e) {}
      return true;
    } catch (e) {
      setValidationCopyStatus('Не удалось скопировать.', true);
      try { toast('Не удалось скопировать детали.', true); } catch (err) {}
    }
    return false;
  }

  function showValidationModal(textOrPayload) {
    const modal = $(IDS.validationModal);
    const body = $(IDS.validationBody);
    if (!modal || !body) return;

    const rawPayload = (textOrPayload && typeof textOrPayload === 'object' && !Array.isArray(textOrPayload))
      ? Object.assign({}, textOrPayload)
      : { log: String(textOrPayload ?? '') };

    const log = String(rawPayload.log || '').trim();
    const exitCode = (typeof rawPayload.exitCode === 'number') ? rawPayload.exitCode : extractValidationExitCode(log);
    const ok = (typeof rawPayload.ok === 'boolean') ? !!rawPayload.ok : (exitCode === 0);
    const lineCol = rawPayload.lineCol || extractYamlLineCol([rawPayload.error, rawPayload.hint, rawPayload.summary, log].filter(Boolean).join('\n'));
    const rawSummary = String(
      rawPayload.summary ||
      firstMeaningfulValidationLine(log) ||
      rawPayload.error ||
      (ok ? 'Mihomo сообщает, что конфиг валиден.' : 'Mihomo сообщил об ошибке проверки.')
    ).trim();
    const summary = humanizeValidationMessage(rawSummary, lineCol);
    const kind = normalizeValidationKind(rawPayload.kind, ok);
    const explain = buildValidationExplainItems(Object.assign({}, rawPayload, { ok, log, summary, lineCol }));
    const title = String(rawPayload.title || (ok ? 'Проверка конфигурации пройдена' : 'Проверка конфигурации не пройдена'));
    const subtitle = String(rawPayload.subtitle || 'Проверка выполняется через mihomo -t без сохранения и перезапуска.');
    const leadTitle = String(rawPayload.leadTitle || 'Результат проверки config.yaml');
    const leadDesc = String(rawPayload.leadDesc || summary || subtitle);
    const source = String(rawPayload.source || 'mihomo -t');
    const action = String(rawPayload.action || 'Валидация');
    const icons = { success: 'OK', warning: '!', error: 'ERR', info: 'MH' };
    const badges = { success: 'Готово', warning: 'Внимание', error: 'Ошибка', info: 'Инфо' };

    _lastValidationPayload = {
      kind,
      ok,
      title,
      subtitle,
      leadTitle,
      leadDesc,
      summary,
      explain,
      log,
      exitCode,
      lineCol,
      source,
      action,
      error: rawPayload.error || '',
      hint: rawPayload.hint || '',
    };

    const kicker = $(IDS.validationKicker);
    const titleNode = $(IDS.validationTitle);
    const subtitleNode = $(IDS.validationSubtitle);
    const iconNode = $(IDS.validationIcon);
    const leadTitleNode = $(IDS.validationLeadTitle);
    const leadDescNode = $(IDS.validationLeadDesc);
    const badgeNode = $(IDS.validationBadge);
    const grid = $(IDS.validationGrid);
    const summaryWrap = $(IDS.validationSummaryWrap);
    const summaryNode = $(IDS.validationSummary);
    const explainWrap = $(IDS.validationExplainWrap);
    const explainNode = $(IDS.validationExplain);
    const sidePanel = $(IDS.validationSidePanel);
    const logWrap = $(IDS.validationLogWrap);

    try { modal.dataset.kind = kind; } catch (e) {}
    if (kicker) kicker.textContent = String(rawPayload.kicker || 'Mihomo / validate');
    if (titleNode) titleNode.textContent = title;
    if (subtitleNode) subtitleNode.textContent = subtitle;
    if (iconNode) iconNode.textContent = icons[kind] || 'MH';
    if (leadTitleNode) leadTitleNode.textContent = leadTitle;
    if (leadDescNode) leadDescNode.textContent = leadDesc;
    if (badgeNode) badgeNode.textContent = badges[kind] || 'Инфо';

    setValidationSectionVisible(summaryWrap, !!summary);
    if (summaryNode) summaryNode.textContent = summary;

    const explainHtml = renderValidationExplainHtml(explain);
    setValidationSectionVisible(explainWrap, !!explainHtml);
    if (explainNode) explainNode.innerHTML = explainHtml;

    const hasLog = !!log;
    if (grid && grid.dataset) grid.dataset.hasLog = hasLog ? '1' : '0';
    if (sidePanel) sidePanel.style.display = hasLog ? '' : 'none';
    setValidationSectionVisible(logWrap, hasLog);
    body.innerHTML = hasLog ? formatValidationLogHtml(log) : '';

    setValidationCopyStatus('', false);
    modal.classList.remove('hidden');
    try {
      const bodyNode = modal.querySelector('.xk-mihomo-validation-body');
      if (bodyNode) bodyNode.scrollTop = 0;
    } catch (e) {}
    try { document.body.classList.add('modal-open'); } catch (e) {}
  }

  function hideValidationModal() {
    const modal = $(IDS.validationModal);
    if (!modal) return;
    modal.classList.add('hidden');
    _lastValidationPayload = null;
    setValidationCopyStatus('', false);
    try { document.body.classList.remove('modal-open'); } catch (e) {}
  }

  async function performValidationFromEditor() {
    const content = String(getEditorText() || '');
    if (!content.trim()) {
      setStatus('config.yaml пустой, проверять нечего.', true);
      return false;
    }

    clearYamlErrorMarker();
    setStatus('Проверяю конфиг через mihomo...', false);

    try {
      const res = await fetch('/api/mihomo/validate_raw', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ config: content }),
      });
      const data = await res.json().catch(() => ({}));
      const log = (data && typeof data.log === 'string') ? data.log : '';

      if (!res.ok) {
        const msg = 'Ошибка проверки конфига: ' + (data && (data.error || res.status));
        showValidationModal({
          ok: false,
          kind: 'error',
          title: 'Проверка не выполнена',
          leadTitle: 'Сервер не смог завершить валидацию',
          leadDesc: msg,
          summary: msg,
          error: data && data.error ? String(data.error) : '',
          hint: data && data.hint ? String(data.hint) : '',
          log,
          source: 'Mihomo API',
          action: 'Валидация',
        });
        setStatus(msg, true);
        return false;
      }

      const firstLine = (log.split('\n').find((l) => l.trim()) || '').trim();
      const firstIssue = firstMeaningfulValidationLine(log);
      if (data.ok) {
        showValidationModal({
          ok: true,
          kind: 'success',
          title: 'Проверка конфигурации пройдена',
          leadTitle: 'Mihomo подтвердил, что конфиг валиден',
          leadDesc: firstIssue || 'Проверка через mihomo -t завершилась без ошибок.',
          summary: firstIssue || 'Конфиг принят без ошибок.',
          log,
          source: 'mihomo -t',
          action: 'Валидация',
        });
        clearYamlErrorMarker();
        setStatus(firstLine || 'mihomo сообщает, что конфиг валиден (exit code 0).', false);
        return true;
      }

      try {
        const lc = extractYamlLineCol(firstLine || log);
        if (lc && Number.isFinite(lc.line)) markYamlErrorLine(Math.max(0, lc.line - 1));
      } catch (e2) {}

      showValidationModal({
        ok: false,
        kind: 'error',
        title: 'Проверка конфигурации не пройдена',
        leadTitle: 'Mihomo нашёл проблему в config.yaml',
        leadDesc: firstIssue || 'Смотрите расшифровку и лог: там указано, где искать причину.',
        summary: firstIssue || 'Конфиг не прошёл проверку.',
        log,
        source: 'mihomo -t',
        action: 'Валидация',
      });
      setStatus('В таком виде конфиг не будет работать: ' + (humanizeValidationMessage(firstIssue || firstLine) || 'ошибка проверки.'), true);
      return false;
    } catch (e) {
      console.error(e);
      const msg = 'Ошибка сети при проверке конфига: ' + e;
      showValidationModal({
        ok: false,
        kind: 'error',
        title: 'Проверка не выполнена',
        leadTitle: 'Не удалось получить ответ от сервера',
        leadDesc: msg,
        summary: msg,
        error: String(e || ''),
        source: 'Браузер / fetch',
        action: 'Валидация',
      });
      setStatus(msg, true);
      return false;
    }
  }

  MP.validateFromEditor = async function validateFromEditor() {
    return performValidationFromEditor();
  };

  // ---------- Templates (config.yaml snippets) ----------

  function bumpLastActivity(kind) {
    try {
      if (typeof window.updateLastActivity === 'function') {
        const fp = getXkeenFilePath('mihomo', '/opt/etc/mihomo/config.yaml');
        window.updateLastActivity(kind || 'info', 'mihomo', fp);
      }
    } catch (e) {}
  }

  function getSelectedTemplateName() {
    const sel = $(IDS.tplSelect);
    if (!sel) return null;
    const v = String(sel.value || '').trim();
    return v || null;
  }

  MP.loadTemplatesList = async function loadTemplatesList(opts) {
    try {
      const o = opts || {};
      const silent = !!o.silent;
      if (!silent) setStatus('Загрузка списка шаблонов...', false);

      const res = await fetch('/api/mihomo-templates');
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) {
        if (!silent) setStatus((data && data.error) || 'Не удалось загрузить список шаблонов.', true);
        return false;
      }
      _templates = Array.isArray(data.templates) ? data.templates : [];
      _templatesLoaded = true;

      const sel = $(IDS.tplSelect);
      if (sel) {
        const current = sel.value;
        sel.innerHTML = '<option value="">Выберите шаблон</option>';
        _templates.forEach((t) => {
          const name = String(t && t.name ? t.name : '').trim();
          if (!name) return;
          const opt = document.createElement('option');
          opt.value = name;
          opt.textContent = name;
          sel.appendChild(opt);
        });
        if (current) sel.value = current;
      }

      if (!silent) setStatus('Шаблоны загружены: ' + _templates.length, false);
      bumpLastActivity('loaded');
      return true;
    } catch (e) {
      console.error(e);
      setStatus('Ошибка загрузки списка шаблонов.', true);
      return false;
    }
  };

  MP.saveEditorAsTemplate = async function saveEditorAsTemplate() {
    const content = String(getEditorText() || '');
    if (!content.trim()) {
      setStatus('config.yaml пустой — нечего сохранять в шаблон.', true);
      return false;
    }

    const name = window.prompt('Имя шаблона (например: myprofile.yaml):', _chosenTemplateName || '');
    if (!name) {
      setStatus('Сохранение шаблона отменено.', false);
      return false;
    }

    try {
      setStatus('Сохраняю шаблон...', false);
      const res = await fetch('/api/mihomo-template', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name, content }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) {
        setStatus((data && data.error) || 'Не удалось сохранить шаблон.', true);
        return false;
      }
      _chosenTemplateName = name;
      setStatus('Шаблон сохранён: ' + name, false);
      bumpLastActivity('saved');
      // Refresh list but silently.
      try { await MP.loadTemplatesList({ silent: true }); } catch (e) {}
      return true;
    } catch (e) {
      console.error(e);
      setStatus('Ошибка сохранения шаблона.', true);
      return false;
    }
  };

  MP.loadSelectedTemplateToEditor = async function loadSelectedTemplateToEditor(opts) {
    const options = opts || {};
    const confirmDirty = !Object.prototype.hasOwnProperty.call(options, 'confirmDirty') || !!options.confirmDirty;

    try {
      if (!_templatesLoaded) {
        await MP.loadTemplatesList({ silent: true });
      }

      const chosen = getSelectedTemplateName();
      if (!chosen) {
        // Convenience: allow choosing by number if select is empty
        if (_templates && _templates.length) {
          const msg = _templates
            .map((t, i) => `${i + 1}. ${t.name}`)
            .join('\n');
          const num = window.prompt('Выбери номер шаблона:\n' + msg);
          if (!num) {
            setStatus('Шаблон не выбран.', true);
            return false;
          }
          const idx = parseInt(num, 10) - 1;
          if (!Number.isFinite(idx) || idx < 0 || idx >= _templates.length) {
            setStatus('Некорректный номер шаблона.', true);
            return false;
          }
          const tpl = _templates[idx];
          const templateConfirmText = 'Заменить содержимое редактора шаблоном ' + (tpl.name || 'template') + '?';
          const ok = await confirmAction({
            title: 'Загрузить шаблон',
            message: templateConfirmText,
            okText: 'Загрузить',
            cancelText: 'Отмена',
            danger: true,
          }, templateConfirmText);
          if (!ok) {
            setStatus('Загрузка шаблона отменена.', false);
            return false;
          }
          _chosenTemplateName = tpl.name;
        } else {
          setStatus('Шаблон не выбран.', true);
          return false;
        }
      } else {
        _chosenTemplateName = chosen;
      }

      if (confirmDirty && !(await confirmDiscardDirtyEditorChanges({
        title: 'Загрузить шаблон',
        message: 'Заменить содержимое редактора шаблоном "' + (_chosenTemplateName || 'template') + '"? Несохранённые изменения будут потеряны.',
        okText: 'Загрузить',
        cancelText: 'Отмена',
      }))) {
        setStatus('Загрузка шаблона отменена.', false);
        return false;
      }

      setStatus('Загрузка шаблона...', false);
      const res = await fetch('/api/mihomo-template?name=' + encodeURIComponent(_chosenTemplateName));
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) {
        setStatus((data && data.error) || 'Не удалось загрузить шаблон.', true);
        return false;
      }
      const content = data.content || '';
      setEditorTextClean(content);
      _configReloadPending = false;
      setStatus('Шаблон ' + _chosenTemplateName + ' загружен в редактор. Не забудьте сохранить config.yaml.', false);
      bumpLastActivity('loaded');
      return true;
    } catch (e) {
      console.error(e);
      setStatus('Ошибка загрузки шаблона.', true);
      return false;
    }
  };

  // ---------- Profiles / backups ----------

  function updateBackupsFilterUI() {
    const label = $(IDS.backupsActiveProfileLabel);
    const checkbox = $(IDS.backupsActiveOnly);
    if (!label || !checkbox) return;
    if (_activeProfileName) {
      label.textContent = _activeProfileName;
      label.title = 'Активный профиль: ' + _activeProfileName;
      label.className = 'routing-editor-badge is-ok xk-mihomo-backups-active-pill';
      checkbox.disabled = false;
    } else {
      label.textContent = 'Активный профиль не выбран';
      label.removeAttribute('title');
      label.className = 'routing-editor-badge is-muted xk-mihomo-backups-active-pill';
      checkbox.disabled = true;
    }
  }

  function getBackupsFilterProfile() {
    const checkbox = $(IDS.backupsActiveOnly);
    if (!checkbox || !checkbox.checked) return null;
    return _activeProfileName || null;
  }

  function formatBackupDate(value) {
    if (!value) return '';
    const d = new Date(value);
    if (Number.isNaN(d.getTime())) return String(value);
    try { return d.toLocaleString(); } catch (e) { return String(value); }
  }

  function showVaultRows(tbody, rows) {
    const panel = $(IDS.profilesPanel);
    const update = () => {
      if (typeof rows === 'string') tbody.innerHTML = rows;
      else tbody.replaceChildren(rows);
    };
    if (panel?.style.display !== 'none' && panel?.getClientRects().length) {
      animateDisclosureChange(panel, update);
    } else {
      update();
    }
  }

  function buildMihomoRowBadge(label, tone) {
    const toneClass = tone ? (' is-' + String(tone)) : '';
    return '<span class="routing-editor-badge xk-mihomo-row-badge' + toneClass + '">' + escapeHtml(label || '') + '</span>';
  }

  function buildMihomoMiniButton(action, label, opts) {
    const o = opts && typeof opts === 'object' ? opts : {};
    const cls = ['xk-mihomo-mini-btn'];
    if (o.iconOnly) cls.push('xk-mihomo-mini-btn--icon');
    if (o.tone) cls.push('xk-mihomo-mini-btn--' + String(o.tone));
    const attrs = [
      'type="button"',
      'data-action="' + escapeHtml(action || '') + '"',
      'class="' + cls.join(' ') + '"',
      'title="' + escapeHtml(o.title || label || '') + '"',
      'aria-label="' + escapeHtml(o.ariaLabel || label || '') + '"',
    ];
    if (o.disabled) attrs.push('disabled');
    const glyph = o.icon ? iconHtml(o.icon, 'xk-btn-inline-glyph') : '';
    const text = o.shortLabel
      ? '<span class="xk-mihomo-row-action-label" aria-hidden="true">' + escapeHtml(o.shortLabel) + '</span>'
      : o.iconOnly
      ? '<span class="xk-visually-hidden">' + escapeHtml(label || '') + '</span>'
      : '<span class="xk-mihomo-mini-btn-label">' + escapeHtml(label || '') + '</span>';
    return '<button ' + attrs.join(' ') + '>' + glyph + text + '</button>';
  }

  function buildMihomoNamePill(text) {
    return '<span class="xk-mihomo-name-pill" title="' + escapeHtml(text || '') + '">' + escapeHtml(text || '') + '</span>';
  }

  function parseBackupFilename(filename) {
    const m = filename && filename.match(/^(.+?)_(\d{8})_(\d{6})\.yaml$/);
    if (!m) return { profile: null, created: null };
    const base = m[1];
    const profile = base.endsWith('.yaml') ? base : base + '.yaml';
    let created = null;
    try {
      const year = Number(m[2].slice(0, 4));
      const month = Number(m[2].slice(4, 6)) - 1;
      const day = Number(m[2].slice(6, 8));
      const hours = Number(m[3].slice(0, 2));
      const minutes = Number(m[3].slice(2, 4));
      const seconds = Number(m[3].slice(4, 6));
      const d = new Date(year, month, day, hours, minutes, seconds);
      if (!Number.isNaN(d.getTime())) created = d;
    } catch (e) {
      created = null;
    }
    return { profile, created };
  }

  MP.loadProfiles = async function loadProfiles() {
    const tbody = $(IDS.profilesList);
    if (!tbody) return false;
    try {
      const res = await fetch('/api/mihomo/profiles');
      const data = await res.json().catch(() => null);
      if (!Array.isArray(data)) {
        showVaultRows(tbody, '<tr><td colspan="2">Ошибка загрузки профилей</td></tr>');
        return false;
      }
      _activeProfileName = null;
      if (!data.length) {
        updateBackupsFilterUI();
        showVaultRows(tbody, '<tr><td colspan="2">' + buildMihomoRowBadge('Профили пока не созданы', 'muted') + '</td></tr>');
        return true;
      }
      const rows = document.createDocumentFragment();
      data.forEach((p) => {
        const name = String(p && p.name ? p.name : '');
        const isActive = !!(p && p.is_active);
        if (isActive) _activeProfileName = name;
        const tr = document.createElement('tr');
        tr.dataset.name = name;
        tr.toggleAttribute('data-active', isActive);
        const activateLabel = isActive ? 'Активен' : 'Активировать';
        const activateTitle = isActive ? ('Профиль ' + name + ' уже активен') : ('Активировать профиль ' + name);
        const subscription = p.subscription;
        const usage = formatSubscriptionUsage(subscription?.subscription_usage || p.subscription_usage);
        const address = p.subscription_address || subscription;
        const managed = !!subscription?.managed;
        tr.toggleAttribute('data-managed', managed);
        tr.dataset.subscriptionEnabled = subscription?.enabled ? '1' : '0';
        const scheduleLabel = subscription?.enabled ? 'Приостановить автообновление' : 'Включить автообновление';
        const subscriptionStatus = managed && (subscription.last_error
          || (subscription.enabled ? 'Автообновление каждые ' + subscription.interval_hours + ' ч' : 'Автообновление на паузе'));
        const scheduleActions = managed ? [
          buildMihomoMiniButton('refresh-subscription', 'Обновить профиль из подписки', {
            icon: 'refresh', iconOnly: true, shortLabel: 'Обновить', title: 'Обновить профиль из подписки',
          }),
          buildMihomoMiniButton('toggle-subscription', scheduleLabel, {
            icon: subscription.enabled ? 'pause' : 'play', iconOnly: true,
            shortLabel: subscription.enabled ? 'Пауза' : 'Возобновить', title: scheduleLabel,
          }),
        ].join('') : '';
        const intervalEditor = managed ? '<details class="xk-mihomo-vault-details"><summary>Интервал обновления</summary>' +
          '<form data-action="subscription-interval"><label>Часы <input class="xkeen-input" name="interval_hours" ' +
          'type="number" min="1" max="168" required value="' + escapeHtml(subscription.interval_hours) + '"></label>' +
          '<button class="btn-secondary btn-icon xk-mihomo-profile-save-btn" type="submit" aria-label="Сохранить интервал">' +
          iconHtml('save', 'xk-btn-inline-glyph') + '</button></form></details>' : '';
        tr.innerHTML = [
          '<td><div class="xk-mihomo-profile-identity">' + buildMihomoNamePill(name) +
            (isActive ? buildMihomoRowBadge('Активен', 'ok') : '') + '</div>' +
            (managed ? '<div class="xk-op-field-hint">' + escapeHtml(subscriptionStatus) + '</div>' : '') +
            (usage ? '<div class="xk-op-field-hint">' + escapeHtml(usage) + '</div>' : '') +
            (subscription?.template_last_error && subscription.template_last_error !== subscriptionStatus
              ? '<div class="xk-op-field-hint">' + escapeHtml(subscription.template_last_error) + '</div>' : '') +
            (subscription?.own_rules_conflict && subscription.own_rules_conflict !== subscriptionStatus
              ? '<div class="xk-op-field-hint">' + escapeHtml(subscription.own_rules_conflict) + '</div>' : '') +
            (p.routing_notice ? '<div class="xk-op-field-hint">' + escapeHtml(p.routing_notice) + '</div>' : '') +
            '<div class="xk-mihomo-profile-options">' +
            (address?.migration_host ? '<p>Провайдер предложил новый адрес на ' + escapeHtml(address.migration_host) + '.</p>' +
              buildMihomoMiniButton('accept-subscription-address', 'Проверить новый адрес', { icon: 'check' }) : '') +
            (address?.can_restore_url ? buildMihomoMiniButton('restore-subscription-address', 'Вернуть прежний адрес', { icon: 'refresh' }) : '') +
            buildMihomoMiniButton('own-rules', 'Свои правила', {
              icon: 'edit', title: 'Свои правила профиля',
            }) +
            (subscription?.warnings?.length ? '<details class="xk-mihomo-vault-details"><summary>' +
              (subscription.format === 'xray' ? 'Перенос из Xray' : 'Подробности обновления') + '</summary><ul>' +
              subscription.warnings.map(warning => '<li>' + escapeHtml(warning) + '</li>').join('') + '</ul></details>' : '') +
            intervalEditor +
            '</div></td>',
          '<td><div class="xk-mihomo-row-actions">' +
            buildMihomoMiniButton('load', 'Открыть в редакторе', {
              icon: 'download',
              iconOnly: true,
              shortLabel: 'Открыть',
              title: 'Загрузить профиль в редактор',
            }) +
            buildMihomoMiniButton('activate', activateLabel, {
              icon: 'check',
              tone: isActive ? 'ok' : 'primary',
              iconOnly: true,
              shortLabel: 'Включить',
              title: activateTitle,
              disabled: isActive,
            }) +
            buildMihomoMiniButton('delete', 'Удалить профиль', {
              icon: 'trash',
              tone: 'danger',
              iconOnly: true,
              shortLabel: 'Удалить',
              title: 'Удалить профиль ' + name,
            }) +
            scheduleActions +
          '</div></td>',
        ].join('');
        if (isActive) rows.prepend(tr);
        else rows.appendChild(tr);
      });
      updateBackupsFilterUI();
      showVaultRows(tbody, rows);
      return true;
    } catch (e) {
      console.error(e);
      showVaultRows(tbody, '<tr><td colspan="2">Ошибка загрузки профилей</td></tr>');
      return false;
    }
  };

  MP.loadBackups = async function loadBackups() {
    const tbody = $(IDS.backupsList);
    if (!tbody) return false;
    try {
      let url = '/api/mihomo/backups';
      const profile = getBackupsFilterProfile();
      if (profile) url += '?profile=' + encodeURIComponent(profile);
      const res = await fetch(url);
      const data = await res.json().catch(() => null);
      if (!Array.isArray(data)) {
        showVaultRows(tbody, '<tr><td colspan="2">Ошибка загрузки бэкапов</td></tr>');
        return false;
      }

      if (!data.length) {
        showVaultRows(tbody, '<tr><td colspan="2">' + buildMihomoRowBadge('Бэкапы не найдены', 'muted') + '</td></tr>');
        return true;
      }
      const rows = document.createDocumentFragment();
      data.forEach((b) => {
        const tr = document.createElement('tr');
        tr.dataset.filename = b.filename;

        const created = formatBackupDate(b.created_at);
        const isOwnProfile = !_activeProfileName || !b.profile || _activeProfileName === b.profile;
        const restoreTitle = isOwnProfile
          ? 'Восстановить бэкап'
          : ('Восстановить нельзя: активный профиль (' + _activeProfileName +
            ') не совпадает с профилем бэкапа (' + (b.profile || '') + ')');

        tr.innerHTML = [
          '<td><div class="xk-mihomo-backup-identity"><span class="xk-mihomo-created-at">' + escapeHtml(created || 'Дата неизвестна') + '</span>' +
            (!profile ? buildMihomoNamePill(b.profile || 'Без профиля') : '') + '</div>' +
            '<span class="xk-mihomo-backup-filename">' + escapeHtml(b.filename) + '</span></td>',
          '<td><div class="xk-mihomo-row-actions">' +
            buildMihomoMiniButton('preview', 'Просмотреть бэкап', {
              icon: 'preview',
              iconOnly: true,
              shortLabel: 'Просмотр',
              title: 'Просмотреть и загрузить бэкап в редактор',
            }) +
            buildMihomoMiniButton('restore', 'Восстановить бэкап', {
              icon: 'restore',
              tone: isOwnProfile ? 'primary' : 'muted',
              iconOnly: true,
              shortLabel: 'Вернуть',
              title: restoreTitle,
              disabled: !isOwnProfile,
            }) +
            buildMihomoMiniButton('delete', 'Удалить бэкап', {
              icon: 'trash',
              tone: 'danger',
              iconOnly: true,
              shortLabel: 'Удалить',
              title: 'Удалить бэкап ' + b.filename,
            }) +
          '</div></td>',
        ].join('');
        rows.appendChild(tr);
      });

      showVaultRows(tbody, rows);
      return true;
    } catch (e) {
      console.error(e);
      showVaultRows(tbody, '<tr><td colspan="2">Ошибка загрузки бэкапов</td></tr>');
      return false;
    }
  };

  async function saveProfile({ fromUrl, agent, agentPreset } = {}) {
    const nameInput = $(IDS.newProfileName);
    const urlInput = $('mihomo-new-profile-url');
    const nameError = $('mihomo-new-profile-name-error');
    const name = String((nameInput && nameInput.value) || '').trim();
    const url = fromUrl === false ? '' : String(urlInput?.value || '').trim();
    const cfg = String(getEditorText() || '').trim();
    try {
      if (nameInput) nameInput.setAttribute('aria-invalid', name ? 'false' : 'true');
      if (nameError) nameError.hidden = !!name;
    } catch (e) {}
    if (!name || (!url && !cfg)) {
      setStatus('Введите имя профиля и ссылку подписки или заполните config.yaml.', true);
      return false;
    }

    const format = $('mihomo-new-profile-format')?.value || 'auto';
    const source = url || format === 'xray' || (format === 'auto' && (cfg.startsWith('{') || cfg.startsWith('[')))
      ? {
          ...(url ? { url } : { text: cfg }),
          format,
          auto_update: !!url && !!$('mihomo-new-profile-auto')?.checked,
          interval_hours: $('mihomo-new-profile-interval')?.value || '',
          user_agent: agent ?? $('mihomo-new-profile-user-agent')?.value.trim() ?? '',
          user_agent_preset: agentPreset,
          profile_name: $('mihomo-new-profile-xray-name')?.value.trim() || '',
          allow_approximate: !!$('mihomo-new-profile-approximate')?.checked,
        }
      : null;
    const res = await fetch('/api/mihomo/profiles/' + encodeURIComponent(name), {
      method: 'PUT',
      headers: { 'Content-Type': source ? 'application/json' : 'text/plain; charset=utf-8' },
      body: source ? JSON.stringify(source) : cfg,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.error) {
      const error = new Error(data.error || 'Не удалось сохранить профиль.');
      error.hint = data.hint;
      error.field = data.field;
      throw error;
    }
    return { name, profile: name.endsWith('.yaml') ? name : name + '.yaml', warnings: data.subscription?.warnings || [],
      hasDns: data.subscription?.has_dns === true };
  }

  MP.createProfileFromEditor = async function createProfileFromEditor() {
    try {
      const saved = await saveProfile({ fromUrl: false, agent: '' });
      if (!saved) return false;
      setStatus(['Профиль ' + saved.name + ' создан.', ...saved.warnings].join('\n'), false);
      await MP.loadProfiles();
      return true;
    } catch (e) {
      console.error(e);
      setStatus('Ошибка создания профиля.', true);
      return false;
    }
  };

  async function activateProfile(name, useProfileDns = false) {
    const request = { method: 'POST' };
    if (useProfileDns) {
      request.headers = { 'Content-Type': 'application/json' };
      request.body = JSON.stringify({ use_profile_dns: true });
    }
    const res = await fetch('/api/mihomo/profiles/' + encodeURIComponent(name) + '/activate', request);
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.error) throw new Error(data.error || 'Не удалось активировать профиль.');
    await MP.loadProfiles();
    await MP.loadBackups();
    const editor = await loadLiveConfigIntoEditor();
    if (data.restarted) {
      try { refreshRestartLog(); } catch {}
    }
    return { restarted: !!data.restarted, editorSynced: editor.ok, dns: data.dns };
  }

  function attachProfileWizard() {
    const dialog = $('mihomo-profile-wizard');
    const form = $('mihomo-profile-create-form');
    if (!dialog || !form) return;
    const get = (key) => $('mihomo-new-profile-' + key);
    const fields = {
      url: get('url'), text: get('text'), name: get('name'), agent: get('user-agent'), format: get('format'),
      template: get('template'), primary_group: get('primary-group'), profile_name: get('xray-name'),
      approximate: get('approximate'), interval: get('interval'), template_interval: get('template-interval'),
    };
    const client = get('client');
    const file = get('file');
    const templateDns = get('template-dns');
    const auto = get('auto');
    const advanced = $('mihomo-profile-advanced');
    const submit = $('mihomo-save-profile-btn');
    const feedback = $('mihomo-profile-wizard-feedback');
    const progress = $('mihomo-profile-wizard-progress');
    const preview = $('mihomo-profile-preview');
    const yamlInput = $('mihomo-profile-preview-yaml');
    const previewEngine = $('mihomo-profile-preview-engine-select');
    const expand = dialog.querySelector('[data-modal-expand]');
    const reviewDetails = $('mihomo-profile-review-details');
    const warningPanel = $('mihomo-profile-review-warning-panel');
    const routingPanel = $('mihomo-profile-review-routing-panel');
    const routingDetails = $('mihomo-profile-review-routing');
    const monacoHost = $('mihomo-profile-preview-monaco');
    const description = $('mihomo-profile-source-description');
    const result = $('mihomo-profile-wizard-result');
    const controls = (name) => dialog.querySelector('[data-profile-wizard="' + name + '"]');
    const editYaml = controls('edit-yaml');
    const resetYaml = controls('reset-yaml');
    const mobileLayout = window.matchMedia(MOBILE_LAYOUT_QUERY);
    const placeEditYaml = () => {
      const anchor = mobileLayout.matches ? resetYaml : expand;
      if (editYaml.nextElementSibling !== anchor) anchor.before(editYaml);
    };
    placeEditYaml();
    mobileLayout.addEventListener('change', placeEditYaml);
    const catalog = $('mihomo-template-catalog');
    const catalogButton = $('mihomo-template-catalog-btn');
    const filter = $('mihomo-template-catalog-type');
    const steps = ['source', 'settings', 'review', 'done'];
    let step, opener, source, sourceKey, candidate, controller, saving, saved, applied, catalogIntent, items = [];
    let originalCandidate, originalValid, originalYaml, originalRouting, validatedYaml, previewEditor, previewEditable, reviewName, previewExpired;
    let previewGeneration = 0;
    const remote = () => form.elements.profile_source.value === 'subscription';
    const pasted = () => form.elements.profile_source.value === 'paste';
    const nodeList = () => ['share-links', 'mihomo-nodes', 'xray-nodes', 'sing-box'].includes(source?.format);
    const fullYaml = () => source?.format === 'mihomo' && !source.catalog_type;
    const mergeTemplate = () => fullYaml() && !!fields.template.value;
    const sourceInput = () => remote() ? fields.url : pasted() ? fields.text : form.querySelector('[value="editor"]');
    const inputValue = () => (remote() ? fields.url.value : pasted() ? fields.text.value : String(getEditorText() || '')).trim();
    const isSourceLink = (value) => /^(https?:\/\/|happ\\*:(?:\\?\/){2}crypt[0-9]*\/|(?:prizrak-box|happ|incy):\/\/(?:routing|autorouting|template)\b)/i.test(value);

    async function call(action, body, signal) {
      const response = await fetch('/api/mihomo/subscription/wizard/' + action, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal,
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.ok) throw Object.assign(new Error(data.error || 'Операция не выполнена. Повторите попытку.'), data);
      return data;
    }

    function discard(token) {
      if (token) call('discard', { token }).catch(() => {});
    }

    function resetSource() {
      discard(source?.source_token);
      if (fields.template.value.startsWith('proposal:')) fields.template.value = 'router-universal.yaml';
      templateDns.checked = false;
      source = sourceKey = null;
      resetReview();
      description.hidden = true;
    }

    function report(message = '', kind = '') {
      progress.hidden = kind !== 'busy';
      progress.lastElementChild.textContent = progress.hidden ? '' : message;
      feedback.textContent = kind === 'busy' ? '' : message;
      feedback.dataset.kind = kind;
    }

    function readYaml() {
      return previewEditor ? previewEditor.getValue() : yamlInput.value;
    }

    function setYamlEditing(editing) {
      yamlInput.readOnly = !editing;
      previewEditor?.setOption?.('readOnly', !editing);
      previewEditor?.updateOptions?.({ readOnly: !editing });
      $('mihomo-profile-preview-mode').hidden = !editing;
      editYaml.hidden = !previewEditable || editing || previewExpired;
      resetYaml.hidden = !editing;
    }

    function resetReview() {
      if (candidate !== originalCandidate) discard(candidate);
      discard(originalCandidate);
      candidate = originalCandidate = null;
      originalValid = false;
      originalYaml = validatedYaml = '';
      previewEditable = false;
      previewExpired = false;
      previewGeneration += 1;
      previewEditor?.dispose();
      previewEditor = null;
      yamlInput.value = '';
      yamlInput.hidden = false;
      monacoHost.hidden = true;
      previewEngine.hidden = true;
      preview.hidden = true;
      editYaml.hidden = true;
    }

    async function mountPreviewEditor(engine, persist = false) {
      const generation = ++previewGeneration;
      const isCurrent = () => dialog.open && step === 'review' && generation === previewGeneration;
      const monaco = engine === 'monaco';
      const previous = previewEditor;
      let editor;
      previewEngine.disabled = true;
      try {
        const runtime = await ensureEditorRuntime(engine, { mode: 'yaml' });
        if (!isCurrent()) return;
        const options = {
          value: readYaml(), readOnly: yamlInput.readOnly, tabSize: 2,
          yamlAssist: getMihomoYamlAssistOptions(), quickFixProvider: getMihomoQuickFixProvider(),
        };
        if (monaco) {
          editor = await runtime?.create?.(monacoHost, { ...options, language: 'yaml', wordWrap: 'on' });
          if (!isCurrent()) { editor?.dispose(); return; }
        } else {
          editor = runtime?.create?.(yamlInput, {
            ...options, mode: 'yaml', theme: cmThemeFromPage(), lineNumbers: true, lineWrapping: true, indentUnit: 2,
          });
        }
        if (!editor) throw new Error('Editor unavailable');
        if (monaco) {
          editor.setValue(readYaml());
          editor.updateOptions({ readOnly: yamlInput.readOnly });
          editor.onDidChangeModelContent(onDraftInput);
        } else {
          editor.getWrapperElement().classList.add('xkeen-cm');
          editor.on('change', onDraftInput);
        }
        previous?.dispose();
        previewEditor = editor;
        previewEngine.value = engine;
        yamlInput.hidden = monaco;
        monacoHost.hidden = !monaco;
        editor.layout?.();
        if (!isMihomoExpertModeEnabled()) ensureMihomoSchemaDocument().catch(() => {});
        if (persist) void getEngineHelper()?.set?.(engine);
      } catch (_) {
        if (!isCurrent()) return;
        if (editor && editor !== previewEditor) editor.dispose();
        if (!previous && monaco) return mountPreviewEditor('codemirror');
        previewEngine.value = previous?.onDidChangeModelContent ? 'monaco' : 'codemirror';
        if (persist) toastXkeen('Не удалось загрузить выбранный редактор.', 'warning');
      } finally {
        if (isCurrent()) previewEngine.disabled = false;
      }
    }

    function onDraftInput() {
      if (step !== 'review' || previewExpired) return;
      if (controller) cancelWork();
      if (readYaml() === originalYaml && candidate !== originalCandidate) {
        discard(candidate);
        candidate = originalValid ? originalCandidate : null;
        validatedYaml = originalValid ? originalYaml : null;
        renderReview(originalRouting);
      }
      report();
      syncButtons();
    }

    async function verifyDraft() {
      const text = readYaml();
      await runWork(async (signal) => {
        report('Проверяем правки ядром Mihomo…', 'busy');
        const checked = await call('validate-draft', { candidate: originalCandidate, yaml: text }, signal);
        if (signal.aborted || text !== readYaml()) { discard(checked.candidate); return; }
        if (candidate !== originalCandidate) discard(candidate);
        candidate = checked.candidate;
        if (checked.edited === false) {
          discard(originalCandidate);
          originalCandidate = candidate;
          originalValid = true;
        }
        validatedYaml = text;
        renderReview(checked.routing_preview);
        report();
        $('mihomo-profile-review').focus();
      });
    }

    function fieldError(field, message = '') {
      const control = fields[field];
      const note = $(field === 'name' ? 'mihomo-new-profile-name-error' : 'mihomo-profile-' + field + '-error');
      control.setAttribute('aria-invalid', String(!!message));
      note.textContent = message;
      note.hidden = !message;
      if (message) {
        if (control.closest('details')) control.closest('details').open = true;
        control.focus();
      }
    }

    function showError(error) {
      const message = [error.message, error.hint].filter(Boolean).join(' ');
      if (error.code === 'preview_expired') {
        if (step === 'review' && previewEditable && readYaml() !== originalYaml) {
          previewExpired = true;
          setYamlEditing(false);
          report('Срок проверки истёк. Скопируйте правки из предпросмотра, затем проверьте источник снова.', 'error');
        } else {
          resetSource();
          showStep('source');
          report(message, 'error');
        }
        return;
      }
      if (error.field === 'draft') {
        report(message, 'error');
        const location = /Строка (\d+), столбец (\d+)/i.exec(error.hint || '');
        if (location) {
          if (previewEditor?.setCursor) previewEditor.setCursor({ line: +location[1] - 1, ch: +location[2] - 1 });
          else previewEditor?.setPosition?.({ lineNumber: +location[1], column: +location[2] });
        }
        (previewEditor || yamlInput).focus();
        return;
      }
      if (error.code === 'active_config_changed') {
        resetReview();
        showStep('settings', false);
        report(message, 'error');
        return;
      }
      const field = (error.field === 'text' && !pasted()) || (error.field === 'url' && !remote()) ? '' : error.field;
      if (!fields[field]) {
        report(message, 'error');
        return;
      }
      report();
      showStep(['url', 'text', 'agent', 'format'].includes(field) ? 'source' : 'settings', false);
      fieldError(field, message);
    }

    function syncFields() {
      for (const [name, visible] of Object.entries({
        url: remote(), paste: pasted(), request: remote(), 'custom-agent': remote() && client.value === 'custom',
        template: nodeList() || fullYaml(), xray: source?.format === 'xray',
        'primary-group': mergeTemplate(),
        'template-interval': !!source?.catalog_type || fields.template.value.startsWith('proposal:'),
        'template-dns': mergeTemplate() || (nodeList() && fields.template.value !== 'router-universal.yaml'),
        approximate: source?.format === 'xray' || source?.catalog_type === 'routing' || nodeList() || mergeTemplate(),
        schedule: remote() && !source?.catalog_type,
        interval: auto.checked,
      })) dialog.querySelector('[data-profile-' + name + ']').hidden = !visible;
      fields.interval.disabled = !remote() || !auto.checked || !!source?.catalog_type;
      const plannedAgent = client.value === 'custom' ? fields.agent.value.trim() : client.selectedOptions[0]?.text;
      $('mihomo-profile-client-hint').textContent = source?.user_agent
        ? 'Использован User-Agent ' + source.user_agent + '.'
        : client.value && plannedAgent
          ? 'Запрос от имени ' + plannedAgent + '.'
          : 'По умолчанию используется ' + (fields.format.value === 'xray' ? 'INCY.' : 'Mihomo.');
      $('mihomo-new-profile-name-label').textContent = source?.catalog_type ? 'Имя записи' : 'Имя профиля';
      $('mihomo-new-profile-name-hint').hidden = !!source?.catalog_type;
    }

    function syncButtons() {
      const busy = !!controller || saving;
      submit.disabled = controls('inspect').disabled = controls('back').disabled = busy;
      for (const action of ['legacy-node', 'legacy-hwid']) {
        const button = controls(action);
        if (button) button.disabled = busy;
      }
      controls('close').disabled = saving;
      controls('cancel-work').hidden = !controller;
      editYaml.disabled = resetYaml.disabled = busy;
      if (step === 'review') {
        const unchecked = previewEditable && (!candidate || readYaml() !== validatedYaml);
        const showRouting = !unchecked && !previewExpired && !!routingDetails.childElementCount;
        routingDetails.hidden = routingPanel.hidden = !showRouting;
        controls('details').hidden = !showRouting && warningPanel.hidden;
        const summary = previewExpired ? 'Срок проверки истёк'
          : source?.catalog_type ? 'Готово к добавлению в каталог'
          : unchecked ? 'Требуется проверка YAML'
          : candidate !== originalCandidate ? 'Правки прошли проверку Mihomo' : 'Конфигурация прошла проверку Mihomo';
        $('mihomo-profile-review').textContent = reviewName + ' · ' + summary;
        if (previewExpired) {
          controls('back').hidden = true;
          submit.textContent = 'К источнику';
          submit.dataset.tooltip = 'Вернуться к источнику для повторной проверки';
        } else if (!source?.catalog_type) {
          submit.textContent = unchecked ? 'Проверить правки' : 'Сохранить профиль';
          submit.dataset.tooltip = unchecked ? 'Проверяет отредактированный YAML ядром Mihomo' : 'Сохраняет проверенный профиль для отдельной активации';
        }
      }
      form.setAttribute('aria-busy', String(busy));
    }

    function setPreviewExpanded(expanded) {
      if (dialog.hasAttribute('data-modal-expanded') === expanded) return;
      dialog.toggleAttribute('data-modal-expanded', expanded);
      expand.setAttribute('aria-pressed', String(expanded));
      if (dialog.open) requestAnimationFrame(() => previewEditor?.layout?.());
    }

    function showStep(next, focus = true, animate = next !== step) {
      if (next !== 'review') {
        reviewDetails.close();
        setPreviewExpanded(false);
      }
      expand.hidden = next !== 'review' || preview.hidden;
      previewEngine.hidden = next !== 'review' || preview.hidden;
      step = next;
      dialog.dataset.step = next;
      dialog.scrollTop = 0;
      dialog.querySelector('.xk-mihomo-wizard-content').scrollTop = 0;
      const sections = dialog.querySelectorAll('[data-profile-step]');
      for (const section of sections) {
        section.hidden = section.dataset.profileStep !== next;
        if (section.hidden) cancelAnimation(section);
        else if (animate) animateScreenEnter(section);
      }
      dialog.querySelectorAll('.xk-mihomo-wizard-steps li').forEach((item, index) => {
        if (index === steps.indexOf(next)) item.setAttribute('aria-current', 'step');
        else item.removeAttribute('aria-current');
      });
      controls('back').hidden = !['settings', 'review'].includes(next);
      controls('finish').hidden = next !== 'done';
      submit.hidden = next === 'done' && (applied || !saved?.profile);
      submit.textContent = {
        source: 'Продолжить', settings: 'Проверить',
        review: source?.catalog_type === 'template' ? 'Добавить шаблон' : source?.catalog_type ? 'Добавить маршрутизацию' : 'Сохранить профиль',
        done: 'Активировать',
      }[next];
      submit.dataset.tooltip = {
        source: 'Проверяет источник и открывает настройки импорта',
        settings: 'Собирает профиль и проверяет конфигурацию перед сохранением',
        review: source?.catalog_type ? 'Добавляет запись в каталог' : 'Сохраняет профиль для отдельной активации',
        done: 'Переключает активный профиль и перезапускает Mihomo',
      }[next];
      syncFields();
      syncButtons();
      if (focus) ({ source: sourceInput(), settings: fields.name, review: $('mihomo-profile-review'), done: result })[next].focus();
    }

    const requestData = () => ({
      [remote() ? 'url' : 'text']: inputValue(), format: fields.format.value,
      ...(catalogIntent ? { catalog_intent: true } : {}),
      user_agent: remote() && !['happ', 'hwid'].includes(client.value) ? (client.value === 'custom' ? fields.agent.value.trim() : client.value) : '',
      user_agent_preset: remote() && ['happ', 'hwid'].includes(client.value) ? client.value : '',
    });

    function validSource() {
      if (!inputValue() || (remote() && !isSourceLink(inputValue()))) {
        if (remote() || pasted()) fieldError(remote() ? 'url' : 'text', remote() ? 'Введите ссылку на источник.' : 'Вставьте содержимое источника.');
        else report('Загрузите конфигурацию в редактор.', 'error');
        return false;
      }
      if (remote() && client.value === 'custom' && !/^[ -~]{1,256}$/.test(fields.agent.value.trim())) {
        fieldError('agent', 'Введите User-Agent латиницей.');
        return false;
      }
      return true;
    }

    function cancelWork() {
      controller?.abort();
      controller = null;
      report();
      syncButtons();
    }

    async function runWork(work) {
      const workController = new AbortController();
      controller = workController;
      syncButtons();
      try {
        await work(workController.signal);
      } catch (error) {
        if (!workController.signal.aborted && dialog.open) showError(error);
      } finally {
        if (controller === workController) {
          controller = null;
          syncButtons();
        }
      }
    }

    async function inspectSource(advance) {
      if (!validSource()) return;
      const payload = requestData();
      const key = JSON.stringify(payload);
      if (source?.source_token && sourceKey === key) {
        if (advance) showStep('settings');
        return;
      }
      await runWork(async (signal) => {
        resetSource();
        report(remote() ? 'Скачиваем и распознаём источник…' : 'Распознаём источник…', 'busy');
        const { source: found } = await call('read', payload, signal);
        if (signal.aborted || key !== JSON.stringify(requestData()) || !dialog.open) {
          discard(found.source_token);
          return;
        }
        if (found.issue) throw Object.assign(new Error(found.issue.message), found.issue);
        source = found;
        sourceKey = key;
        if (!fields.name.value && found.suggested_name) fields.name.value = found.suggested_name.replace(/[/\\:\x00-\x1f]/g, ' ').trim();
        const advice = $('mihomo-profile-routing-advice');
        const recommendations = Object.entries(found.provider_recommendations || {}).map(([k, v]) => k + '=' + v);
        advice.textContent = [
          found.review_application && 'Ссылка onadd предлагает применение. Проверьте маршрут и DNS перед добавлением.',
          found.routing_proposals?.length && (nodeList() || fullYaml()
            ? 'Доступны предложения провайдера (' + found.proposal_field + '). Выберите их в списке шаблонов.'
            : ''),
          recommendations.length && 'Рекомендации провайдера: ' + recommendations.join(', ') + '.',
        ].filter(Boolean).join(' ');
        advice.hidden = !advice.textContent;
        const label = {
          mihomo: 'Полный YAML Mihomo', xray: 'Профиль Xray JSON', 'mihomo-template': 'Шаблон Mihomo',
          'routing-yaml': 'Маршрутизация', 'routing-json': 'Маршрутизация', 'routing-link': 'Ссылка маршрутизации',
          'share-links': 'Список узлов', 'mihomo-nodes': 'Список узлов', 'xray-nodes': 'Список узлов', 'sing-box': 'Узлы sing-box',
        }[found.format] || 'Источник распознан';
        const usage = formatSubscriptionUsage(found.subscription_usage);
        description.textContent = [label + '.', usage && usage + '.', found.user_agent && 'User-Agent ' + found.user_agent + '.', ...(found.warnings || [])].filter(Boolean).join(' ');
        description.hidden = false;
        $('mihomo-profile-source-summary').textContent = [label, remote() ? found.origin : 'Вставленный конфиг', usage, found.user_agent].filter(Boolean).join(' · ');
        const choices = new Map((found.profile_choices || []).map(choice => [choice.name, choice]));
        fields.profile_name.replaceChildren(
          new Option(found.profile_selection_required ? 'Выберите профиль Xray' : 'Автовыбор', ''),
          ...(found.profile_names || []).map((name) => {
            const choice = choices.get(name);
            return new Option(choice ? name + ' · выходов ' + choice.outbounds + (choice.balancers ? ' · балансировщиков ' + choice.balancers : '') : name, name);
          }),
        );
        $('mihomo-profile-xray-choice-hint').hidden = !found.profile_selection_required;
        fields.primary_group.replaceChildren(new Option('Выберите группу', ''), ...(found.primary_groups || []).map((name) => new Option(name, name)));
        fields.primary_group.value = found.suggested_primary_group || '';
        fields.approximate.checked = false;
        if (nodeList() || fullYaml()) {
          updateTemplateOptions({ reset: true });
          loadCatalog().catch(() => {});
        }
        report();
        syncFields();
        if (advance) {
          showStep('settings', !found.profile_selection_required);
          if (found.profile_selection_required) fields.profile_name.focus();
        }
      });
    }

    function showWarnings(id, warnings) {
      const list = $(id);
      list.replaceChildren(...warnings.map((warning) => {
        const item = document.createElement('li');
        item.textContent = warning;
        return item;
      }));
      list.hidden = !warnings.length;
    }

    function renderReview(routing) {
      const counts = routing?.counts;
      showWarnings('mihomo-profile-review-routing', routing ? [
        counts && 'Узлов — ' + counts.proxies + ' · Провайдеров — ' + counts['proxy-providers'] +
          ' · Групп — ' + counts['proxy-groups'] + ' · Правил — ' + counts.rules,
        'Финальный маршрут — ' + (routing.final || 'правило MATCH отсутствует'),
        routing.dns_changed ? 'DNS изменится. Поля — ' + (routing.dns_fields.join(', ') || 'нет') +
          '. Записей hosts — ' + routing.hosts_count + '.' : 'DNS сохраняется.',
        ...(routing.dns_changes || []),
        routing.graph && 'Основная группа «' + routing.graph.primary + '» → ' + routing.graph.attached.join(', '),
        routing.graph && 'Сохранено групп и узлов — ' + routing.graph.outbounds + '. Провайдеров узлов — ' +
          routing.graph.providers + '. DNS — ' + routing.graph.dns_source + '.',
        routing.fallback && 'Резервный источник — ' + routing.fallback,
      ].filter(Boolean) : []);
    }

    async function prepare() {
      if (sourceKey !== JSON.stringify(requestData())) {
        resetSource();
        showStep('source');
        report('Источник изменился. Проверьте его снова.', 'error');
        return;
      }
      const name = fields.name.value.trim();
      if (!name || /[/\\:\x00-\x1f]/.test(name) || ['.', '..'].includes(name)) {
        fieldError('name', 'Введите имя без слешей и двоеточий.');
        return;
      }
      if (!fields.interval.disabled && !fields.interval.checkValidity()) {
        fieldError('interval', 'Укажите целое число от 1 до 168 часов.');
        return;
      }
      if (!fields.template_interval.closest('[data-profile-template-interval]').hidden && !fields.template_interval.checkValidity()) {
        fieldError('template_interval', 'Укажите целое число от 0 до 8760 часов.');
        return;
      }
      if (mergeTemplate() && !fields.primary_group.value) {
        fieldError('primary_group', 'Выберите основную группу подписки.');
        return;
      }
      if (source.profile_selection_required && !fields.profile_name.value) {
        fieldError('profile_name', 'Выберите профиль Xray для переноса в Mihomo.');
        return;
      }
      await runWork(async (signal) => {
        report('Собираем конфигурацию…', 'busy');
        const template = nodeList() || fullYaml() ? fields.template.value : '';
        const providerRouting = template.startsWith('proposal:') ? Number(template.slice(9)) : null;
        const prepared = await call('prepare', {
          name, source_token: source.source_token, template: providerRouting === null ? template : '', provider_routing: providerRouting,
          primary_group: mergeTemplate() ? fields.primary_group.value : '',
          template_dns: (mergeTemplate() || (nodeList() && template !== 'router-universal.yaml')) && templateDns.checked,
          profile_name: fields.profile_name.value, allow_approximate: fields.approximate.checked,
          auto_update: auto.checked, interval_hours: fields.interval.value,
          template_interval: fields.template_interval.value,
        }, signal);
        if (signal.aborted) { discard(prepared.candidate); return; }
        report(source.catalog_type ? 'Проверяем запись каталога…' : 'Проверяем конфигурацию ядром Mihomo…', 'busy');
        let validated, validationError;
        try {
          validated = (await call('validate', { candidate: prepared.candidate }, signal)).candidate;
        } catch (error) {
          if (!signal.aborted && prepared.editable && prepared.yaml && /^(profile_core_|draft_)/.test(error.code || '')) {
            validationError = error;
          } else {
            throw error;
          }
        } finally {
          if (!validationError) discard(prepared.candidate);
        }
        if (signal.aborted) { discard(validated); return; }
        candidate = validated;
        originalCandidate = validationError ? prepared.candidate : candidate;
        originalValid = !validationError;
        originalYaml = prepared.yaml || '';
        validatedYaml = originalValid ? originalYaml : null;
        originalRouting = prepared.routing_preview;
        reviewName = name;
        previewEditable = prepared.editable === true;
        yamlInput.value = originalYaml;
        preview.hidden = !originalYaml;
        setYamlEditing(!!validationError);
        const warnings = prepared.warnings || [];
        showWarnings('mihomo-profile-review-warnings', warnings);
        warningPanel.hidden = !warnings.length;
        renderReview(originalRouting);
        report();
        showStep('review');
        if (validationError) report([validationError.message, validationError.hint].filter(Boolean).join(' '), 'error');
        if (originalYaml) {
          previewEngine.value = normalizeEngine(getEngineHelper()?.get?.());
          void mountPreviewEditor(previewEngine.value);
        }
      });
    }

    function openWizard({ value = '', preset = '', trigger = $('mihomo-new-profile-btn'), catalogOnly = false } = {}) {
      if (dialog.open) return;
      opener = trigger;
      catalogIntent = catalogOnly;
      form.reset();
      resetSource();
      cancelWork();
      advanced.open = !!preset;
      client.value = preset;
      if (value && !isSourceLink(value.trim())) {
        form.elements.profile_source.value = 'paste';
        fields.text.value = value;
      } else fields.url.value = value;
      for (const field of Object.keys(fields)) fieldError(field);
      saved = null;
      applied = saving = false;
      dialog.showModal();
      showStep('source', !mobileLayout.matches, false);
    }

    async function loadCatalog() {
      const response = await fetch('/api/mihomo/subscription/catalog');
      const data = await response.json();
      if (!response.ok || !data.ok) throw new Error('Не удалось загрузить каталог.');
      items = data.items;
      updateTemplateOptions();
      renderCatalog();
    }

    function updateTemplateOptions({ reset = false } = {}) {
      const selection = reset ? '' : fields.template.value;
      fields.template.replaceChildren(new Option('Xkeen Router Universal', 'router-universal.yaml'), ...items
        .filter((item) => item.usable && item.name !== 'router-universal.yaml')
        .map((item) => new Option(item.title || item.name, item.id || item.name)), ...(source?.routing_proposals || [])
        .map((proposal, index) => new Option('От провайдера · ' + proposal.name, 'proposal:' + index)));
      if (fullYaml()) fields.template.prepend(new Option('Маршрутизация провайдера', '', true));
      if ([...fields.template.options].some((option) => option.value === selection)) fields.template.value = selection;
    }

    function renderCatalog() {
      const list = $('mihomo-template-catalog-items');
      list.replaceChildren();
      for (const [title, builtin] of [['Встроенные', true], ['Ваши', false]]) {
        const group = document.createElement('section');
        group.className = 'xk-mihomo-catalog-group';
        const heading = document.createElement('h5');
        heading.textContent = title;
        group.append(heading);
        list.append(group);
        const matching = items.filter((item) => item.builtin === builtin && (!filter.value || item.type === filter.value));
        for (const item of matching) {
          const row = document.createElement('div');
          row.className = 'xk-mihomo-catalog-row';
          row.classList.toggle('is-builtin', builtin);
          const name = document.createElement('strong');
          name.textContent = item.name;
          const info = document.createElement('span');
          info.textContent = [
            item.source, item.origin_format,
            item.last_success_ts ? new Date(item.last_success_ts * 1000).toLocaleString() : item.refreshable && 'Без обновлений',
            item.last_error, item.fallback && 'Резервный источник ' + item.fallback,
            item.candidate_ready && 'Скачана версия для проверки с профилем',
          ].filter(Boolean).join(' · ');
          row.append(name, info);
          if (item.refreshable) {
            const schedule = document.createElement('form');
            const hours = document.createElement('input');
            hours.type = 'number';
            hours.min = '0';
            hours.max = '8760';
            hours.required = true;
            hours.value = item.update_interval ?? '24';
            hours.inputMode = 'numeric';
            hours.className = 'xkeen-input';
            hours.setAttribute('aria-label', 'Интервал обновления «' + item.name + '», часы');
            const apply = document.createElement('button');
            apply.type = 'submit';
            apply.className = 'btn-secondary';
            apply.textContent = 'Сохранить интервал';
            const interval = document.createElement('label');
            interval.textContent = 'Интервал, ч';
            interval.append(hours);
            schedule.append(interval, apply);
            schedule.addEventListener('submit', async event => {
              event.preventDefault();
              apply.disabled = true;
              const status = $('mihomo-template-catalog-status');
              status.dataset.kind = '';
              try {
                const response = await fetch('/api/mihomo/subscription/catalog/' + encodeURIComponent(item.name) + '/schedule', {
                  method: 'POST', headers: { 'Content-Type': 'application/json' },
                  body: JSON.stringify({ interval_hours: hours.valueAsNumber }),
                });
                if (!response.ok) throw new Error('Не удалось сохранить интервал шаблона.');
                await loadCatalog();
                status.textContent = hours.valueAsNumber ? 'Интервал шаблона сохранён.' : 'Автообновление шаблона выключено.';
                status.dataset.kind = 'success';
              } catch (error) {
                status.textContent = error.message;
                status.dataset.kind = 'error';
              } finally {
                apply.disabled = false;
              }
            });
            row.append(schedule);
          }
          group.append(row);
        }
        if (!matching.length) {
          const empty = document.createElement('p');
          empty.className = 'xk-mihomo-catalog-empty';
          empty.textContent = 'Нет записей';
          group.append(empty);
        }
      }
    }

    function openCatalog() {
      catalog.showModal();
      catalog.querySelector('.xk-mihomo-catalog').scrollTop = 0;
      const status = $('mihomo-template-catalog-status');
      status.dataset.kind = '';
      status.textContent = 'Загружаем каталог…';
      loadCatalog().then(() => { status.textContent = ''; }).catch((error) => {
        status.textContent = error.message;
        status.dataset.kind = 'error';
      });
    }

    $('mihomo-new-profile-btn')?.addEventListener('click', (event) => openWizard({ trigger: event.currentTarget }));
    for (const button of document.querySelectorAll('[data-mihomo-profile-import]')) {
      button.addEventListener('click', (event) => openWizard({ trigger: event.currentTarget }));
    }
    document.addEventListener('xkeen:mihomo-profile-wizard', (event) => openWizard({
      value: event.detail?.value || event.detail?.url || '', preset: event.detail?.preset || '',
      trigger: $(event.detail?.opener || 'mihomo-profile-menu-btn'),
    }));
    catalogButton?.addEventListener('click', openCatalog);
    filter.addEventListener('change', renderCatalog);
    $('mihomo-template-catalog-close').addEventListener('click', () => catalog.close());
    catalog.addEventListener('close', () => {
      if (!dialog.open) catalogButton?.closest('details')?.querySelector('summary')?.focus({ preventScroll: true });
    });
    $('mihomo-template-catalog-add').addEventListener('click', () => {
      catalog.close();
      openWizard({ trigger: catalogButton, catalogOnly: true });
    });
    controls('inspect').addEventListener('click', () => inspectSource(false));
    previewEngine.addEventListener('change', () => void mountPreviewEditor(previewEngine.value, true));
    editYaml.addEventListener('click', () => {
      setYamlEditing(true);
      (previewEditor || yamlInput).focus();
    });
    resetYaml.addEventListener('click', () => {
      if (previewEditor) previewEditor.setValue(originalYaml);
      else yamlInput.value = originalYaml;
      onDraftInput();
      setYamlEditing(false);
      editYaml.focus();
    });
    yamlInput.addEventListener('input', onDraftInput);
    file.addEventListener('change', async () => {
      const selected = file.files[0];
      if (!selected) return;
      if (selected.size > 2 * 1024 * 1024) {
        fieldError('text', 'Файл превышает 2 МиБ.');
        file.value = '';
        return;
      }
      try {
        const text = await selected.text();
        if (!dialog.open || !pasted() || file.files[0] !== selected) return;
        fields.text.value = text;
        fields.text.dispatchEvent(new Event('input', { bubbles: true }));
      } catch (_) {
        if (dialog.open && pasted()) fieldError('text', 'Не удалось прочитать файл.');
      }
    });
    for (const [name, part, getter] of [
      ['legacy-node', 'import', 'getMihomoImportApi'],
      ['legacy-hwid', 'hwid_sub', 'getMihomoHwidSubApi'],
    ]) {
      const button = controls(name);
      button?.addEventListener('click', () => runWork(async (signal) => {
        const value = inputValue();
        const module = await loadModulePart('engine.mihomo', part).catch(() => null);
        if (signal.aborted || !dialog.open) return;
        const api = module?.[getter]?.();
        if (typeof api?.openWithInput !== 'function') {
          throw new Error('Не удалось открыть «' + button.textContent.trim() + '». Повторите попытку.');
        }
        // Let the wizard restore focus before the new tool focuses its input.
        const closed = new Promise(resolve => dialog.addEventListener('close', resolve, { once: true }));
        dialog.close();
        await closed;
        await api.openWithInput(value, { mode: 'auto', parse: !!value });
      }));
    }
    form.addEventListener('input', (event) => {
      const field = Object.keys(fields).find((key) => fields[key] === event.target);
      if (field) fieldError(field);
      if (step === 'source') {
        cancelWork();
        resetSource();
      } else if (step === 'settings') {
        if (controller) cancelWork();
        resetReview();
      }
      syncFields();
    });
    form.addEventListener('change', syncFields);
    controls('back').addEventListener('click', () => {
      report();
      if (step === 'review') resetReview();
      showStep(step === 'review' ? 'settings' : 'source');
    });
    controls('cancel-work').addEventListener('click', () => {
      cancelWork();
      report('Проверка отменена. Можно продолжить с теми же данными.');
      submit.focus();
    });
    expand.addEventListener('click', (event) => {
      event.stopPropagation(); // This native dialog owns its expand button.
      setPreviewExpanded(!dialog.hasAttribute('data-modal-expanded'));
    });
    controls('details').addEventListener('click', () => reviewDetails.showModal());
    reviewDetails.querySelector('.modal-close').addEventListener('click', () => reviewDetails.close());
    for (const action of ['close', 'finish']) controls(action).addEventListener('click', () => dialog.close());
    dialog.addEventListener('cancel', (event) => { if (saving) event.preventDefault(); });
    dialog.addEventListener('close', () => {
      reviewDetails.close();
      setPreviewExpanded(false);
      cancelWork();
      resetSource();
      if (catalog.open) return;
      const target = opener?.getClientRects().length ? opener : opener?.closest('details')?.querySelector('summary') || $(IDS.profilesHeader);
      target?.focus({ preventScroll: true });
    });

    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      if (controller || saving) return;
      if (step === 'source') return inspectSource(true);
      if (step === 'settings') return prepare();
      if (previewExpired) {
        resetSource();
        showStep('source');
        report();
        return;
      }
      if (step === 'review' && previewEditable && (!candidate || readYaml() !== validatedYaml)) return verifyDraft();
      saving = true;
      syncButtons();
      try {
        if (step === 'review') {
          report(source.catalog_type ? 'Добавляем запись в каталог…' : 'Сохраняем профиль…', 'busy');
          saved = await call('save', { candidate });
          resetReview();
          result.textContent = saved.profile ? 'Сохранён профиль «' + saved.profile + '».' : 'Добавлено в каталог «' + saved.item + '».';
          if (saved.edited) result.textContent += ' YAML сохранён с вашими правками.';
          showWarnings('mihomo-profile-wizard-warnings', saved.subscription?.warnings || []);
          $('mihomo-profile-activation-hint').hidden = !saved.profile;
          $('mihomo-profile-use-dns').hidden = saved.subscription?.has_dns !== true;
          $('mihomo-profile-dns-hint').hidden = saved.subscription?.has_dns !== true;
          $('mihomo-profile-dirty-confirm').hidden = !saved.profile || !isEditorDirty();
          report();
          showStep('done');
          if (saved.profile) await MP.loadProfiles();
          else MP.loadTemplatesList({ silent: true });
        } else if (step === 'done' && saved?.profile) {
          const confirmation = $('mihomo-profile-dirty-confirm');
          if (isEditorDirty() && !confirmation.querySelector('input').checked) {
            confirmation.hidden = false;
            confirmation.querySelector('input').focus();
            report('Подтвердите замену изменений редактора.', 'error');
            return;
          }
          report('Активируем профиль и перезапускаем Mihomo…', 'busy');
          const status = await activateProfile(saved.profile, !$('mihomo-profile-use-dns').hidden && $('mihomo-profile-use-dns').querySelector('input').checked);
          if (!status.restarted) throw new Error('Профиль выбран, но запуск Mihomo не подтверждён.');
          applied = true;
          result.textContent = 'Активен профиль «' + saved.profile + '».';
          $('mihomo-profile-activation-hint').hidden = true;
          $('mihomo-profile-use-dns').hidden = true;
          $('mihomo-profile-dns-hint').hidden = true;
          confirmation.hidden = true;
          const dnsMessage = status.dns?.error || (status.dns?.enabled
            ? status.dns.mode_fallback ? 'DNS подписки включён в режиме redir-host.' : 'DNS подписки включён.'
            : '');
          const editorMessage = status.editorSynced ? '' : 'Активный конфиг изменён. Загрузите config.yaml в редактор повторно.';
          report([dnsMessage, editorMessage].filter(Boolean).join(' '), status.dns?.error || editorMessage ? 'error' : '');
          showStep('done');
        }
      } catch (error) {
        showError(error);
      } finally {
        saving = false;
        syncButtons();
      }
    });

    const viewport = window.visualViewport;
    viewport?.addEventListener('resize', () => {
      dialog.style.setProperty('--xk-wizard-viewport', viewport.height + 'px');
    });
  }

  MP.cleanBackups = async function cleanBackups() {
    const limitInput = $(IDS.backupsCleanLimit);
    const limit = limitInput ? limitInput.valueAsNumber : 5;
    if (!Number.isInteger(limit) || limit < 0) {
      setStatus('Лимит должен быть целым числом ≥ 0.', true);
      limitInput?.focus();
      return false;
    }

    const profile = getBackupsFilterProfile();
    const scope = profile ? 'профиля «' + profile + '»' : 'всех профилей';
    const confirmText = limit === 0 ? 'Удалить все бэкапы ' + scope + '?'
      : 'Оставить последние ' + limit + ' бэкапов ' + scope + '?';

    const ok = await confirmAction({
      title: 'Очистить бэкапы',
      message: confirmText,
      okText: 'Очистить',
      cancelText: 'Отменить',
      danger: true,
    }, confirmText);

    if (!ok) return false;

    try {
      const res = await fetch('/api/mihomo/backups/clean', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ limit, profile }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || data.error) {
        setStatus(data.error || 'Ошибка очистки бэкапов.', true);
        return false;
      }
      const remaining = (data.remaining && data.remaining.length) || 0;
      let msg = 'Очистка бэкапов выполнена. Осталось ' + remaining + ' файлов.';
      if (profile) msg += ' Профиль: ' + profile + '.';
      setStatus(msg, false);
      await MP.loadBackups();
      return true;
    } catch (e) {
      console.error(e);
      setStatus('Ошибка очистки бэкапов.', true);
      return false;
    }
  };

  async function editOwnRules(name, opener) {
    const dialog = $('mihomo-own-rules');
    if (!dialog || dialog.open) return;
    const form = dialog.querySelector('form');
    const get = key => dialog.querySelector('[data-rules-' + key + ']');
    const list = get('list');
    const empty = get('empty');
    const note = get('status');
    const add = get('add');
    const addProvider = get('add-provider');
    const addGroup = get('add-group');
    const save = get('save');
    const saveLabel = get('save-label');
    const close = get('close');
    const copy = get('copy');
    const copySave = get('copy-save');
    const confirmation = get('confirm');
    const allowDisable = form.elements.allow_disable;
    const copyName = form.elements.copy_name;
    const url = '/api/mihomo/profiles/' + encodeURIComponent(name);
    let loaded;
    let items = [];
    let busy = false;
    async function request(path, method, body) {
      const res = await fetch(url + path, body ? {
        method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
      } : undefined);
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw Object.assign(new Error([data.error, data.hint].filter(Boolean).join(' ') || 'Не удалось выполнить запрос.'), data);
      return data;
    }
    function setBusy(value, action) {
      busy = value;
      save.setAttribute('aria-busy', String(value && action === save));
      copySave.setAttribute('aria-busy', String(value && action === copySave));
      close.disabled = copySave.disabled = value;
      add.disabled = addProvider.disabled = addGroup.disabled = value || items.length >= 128;
      save.disabled = value || !loaded;
      list.inert = value;
    }
    function showStatus(message, error = false) {
      note.textContent = message;
      note.toggleAttribute('data-error', error);
      if (error) note.focus();
    }
    function options(values, selected) {
      return [...new Set([...(selected ? [selected] : []), ...values])].map(value =>
        '<option value="' + escapeHtml(value) + '"' + (value === selected ? ' selected' : '') + '>' +
        escapeHtml(value) + (values.includes(value) ? '' : ' · отсутствует') + '</option>'
      ).join('');
    }
    function targetOptions(values, selected, types) {
      return [...new Set([...(selected ? [selected] : []), ...values])].map(value =>
        '<option value="' + escapeHtml(value) + '"' + (value === selected ? ' selected' : '') + '>' +
        escapeHtml(value + (types?.[value] ? ' · ' + types[value] : '')) + '</option>'
      ).join('');
    }
    function ruleTargets(selected) {
      const { targets = [], target_types: types } = loaded.conflict || loaded;
      const groups = items.filter(item => item.type === 'PROXY-GROUP').map(item => item.value.trim()).filter(Boolean);
      return targetOptions([...targets, ...groups], selected, { ...types, ...Object.fromEntries(groups.map(name => [name, 'smart'])) });
    }
    function regexMatches(pattern, value) {
      if (!pattern) return false;
      try { return new RegExp(pattern).test(value); } catch (error) { return false; }
    }
    function regexLiteral(value) {
      return String(value).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    }
    function pickerNodeName(name) {
      const code = nodeCountryCode(name);
      if (!code) return escapeHtml(name);
      return countryFlag(code).svg + escapeHtml(nodeDisplayName(name, code));
    }
    function providerNodePicker(item, choices) {
      const provider = (choices.proxy_providers || []).find(row => row.name === item.value);
      const nodes = Array.isArray(provider?.nodes) ? provider.nodes : [];
      if (!nodes.length) return '<p class="xk-mihomo-provider-nodes-empty">Узлы провайдера пока недоступны. Обновите provider или задайте фильтр вручную.</p>';
      const checks = nodes.map(node => {
        const name = String(node.name || '');
        const checked = regexMatches(item['exclude-filter'], name) || regexMatches(item.filter, name);
        return '<label data-provider-node-row><input type="checkbox" data-provider-node value="' + escapeHtml(name) + '"' + (checked ? ' checked' : '') + '><span>' +
          pickerNodeName(name) + '</span><small>' + escapeHtml([node.type, node.server].filter(Boolean).join(' · ')) + '</small></label>';
      }).join('');
      return '<div class="xk-mihomo-provider-node-picker"><label class="xk-mihomo-profile-field">Поиск сервера<input data-provider-search maxlength="128" placeholder="Имя сервера"></label>' +
        '<div class="xk-mihomo-provider-nodes" data-provider-nodes>' + checks + '</div>' +
        '<div class="xk-mihomo-wizard-actions xk-mihomo-provider-node-actions">' +
        '<button type="button" class="btn-secondary" data-provider-apply="filter">Оставить отмеченные</button>' +
        '<button type="button" class="btn-secondary" data-provider-apply="exclude-filter">Исключить отмеченные</button></div></div>';
    }
    function smartGroupPicker(item, choices) {
      const nodes = Array.isArray(choices.proxy_nodes) ? choices.proxy_nodes : [];
      if (!nodes.length) return '<p class="xk-mihomo-provider-nodes-empty">В профиле пока нет серверов для Smart-группы. Добавьте proxy или provider с узлами.</p>';
      const checks = nodes.map(node => {
        const name = String(node.name || '');
        return '<label data-smart-node-row><input type="checkbox" data-smart-node value="' + escapeHtml(name) + '"' + (item.nodes?.includes(name) ? ' checked' : '') + '><span>' + pickerNodeName(name) + '</span><small>' + escapeHtml([node.provider, node.type, node.server].filter(Boolean).join(' · ')) + '</small></label>';
      }).join('');
      return '<div class="xk-mihomo-provider-node-picker"><label class="xk-mihomo-profile-field">Поиск сервера<input data-smart-search maxlength="128" placeholder="Имя сервера"></label>' +
        '<div class="xk-mihomo-provider-nodes" data-smart-nodes>' + checks + '</div>' +
        '<div class="xk-mihomo-wizard-fields xk-mihomo-smart-options">' +
        '<label class="xk-mihomo-profile-field">URL проверки<input data-smart-key="url" maxlength="2048" value="' + escapeHtml(item.url || 'https://www.gstatic.com/generate_204') + '"></label>' +
        '<label class="xk-mihomo-profile-field">Интервал, секунд<input data-smart-key="interval" inputmode="numeric" value="' + escapeHtml(item.interval ?? 300) + '"></label>' +
        '<label class="xk-mihomo-profile-field">Допуск, мс<input data-smart-key="tolerance" inputmode="numeric" value="' + escapeHtml(item.tolerance ?? 0) + '"></label>' +
        '<label class="xk-mihomo-wizard-check"><input type="checkbox" data-smart-key="uselightgbm"' + (item.uselightgbm ? ' checked' : '') + '> Использовать LightGBM</label></div>' +
        '<p class="xk-mihomo-provider-nodes-hint">Smart будет проверять отмеченные серверы и выбирать лучший по весу.</p></div>';
    }
    function render(changedIndex) {
      const choices = { ...loaded, ...(loaded.conflict || {}) };
      empty.hidden = items.length > 0;
      list.innerHTML = items.map((item, index) => {
        const inputClass = ' class="xkeen-input xk-mihomo-profile-input"';
        const option = (value, label, selected) =>
          '<option value="' + value + '"' + (selected ? ' selected' : '') + '>' + label + '</option>';
        const provider = item.type === 'RULE-SET';
        const proxyProvider = item.type === 'PROXY-PROVIDER';
        const proxyGroup = item.type === 'PROXY-GROUP';
        if (proxyProvider) {
          return '<fieldset data-index="' + index + '"' + (index === changedIndex ? ' data-rule-changed' : '') + '>' +
            '<legend>Фильтр провайдера ' + (index + 1) + '</legend><div class="xk-mihomo-wizard-fields">' +
            '<label class="xk-mihomo-profile-field">Провайдер<select data-key="value"' + inputClass + '><option value="">Выберите провайдер</option>' +
            (choices.proxy_providers || []).map(row => '<option value="' + escapeHtml(row.name) + '"' + (row.name === item.value ? ' selected' : '') + '>' +
              escapeHtml(row.name) + '</option>').join('') + '</select></label>' +
            '<label class="xk-mihomo-profile-field">Фильтр (регулярное выражение)<input data-key="filter" maxlength="512" value="' + escapeHtml(item.filter || '') + '"' + inputClass + ' placeholder="(?i)ru|russia"></label>' +
            '<label class="xk-mihomo-profile-field">Исключить по имени<input data-key="exclude-filter" maxlength="512" value="' + escapeHtml(item["exclude-filter"] || '') + '"' + inputClass + ' placeholder="test|backup"></label>' +
            '<label class="xk-mihomo-profile-field">Исключить по типу<input data-key="exclude-type" maxlength="512" value="' + escapeHtml(item["exclude-type"] || '') + '"' + inputClass + ' placeholder="ss|http"></label>' +
            '</div>' + providerNodePicker(item, choices) +
            '<div class="xk-mihomo-wizard-actions"><button type="button" class="btn-secondary" data-remove>Удалить</button></div></fieldset>';
        }
        if (proxyGroup) {
          const selectors = (choices.targets || []).filter(name => choices.target_types?.[name] === 'select');
          return '<fieldset data-index="' + index + '" data-smart-group' +
            (index === changedIndex ? ' data-rule-changed' : '') +
            (item.id && item.id === loaded.conflict?.id ? ' data-conflict' : '') + '>' +
            '<legend>Smart-группа ' + (index + 1) + '</legend><div class="xk-mihomo-wizard-fields">' +
            '<label class="xk-mihomo-profile-field">Имя группы<input data-key="value" maxlength="128" value="' + escapeHtml(item.value || '') + '"' + inputClass + ' placeholder="Smart VPN"></label>' +
            '<label class="xk-mihomo-profile-field">Добавить в селектор<select data-smart-key="target"' + inputClass + '>' +
            '<option value="">Без привязки</option>' + options(selectors, item.target) + '</select></label>' +
            '</div>' + smartGroupPicker(item, choices) + '<div class="xk-mihomo-wizard-actions"><button type="button" class="btn-secondary" data-remove>Удалить</button></div></fieldset>';
        }
        return '<fieldset data-index="' + index + '"' + (index === changedIndex ? ' data-rule-changed' : '') +
          (item.id && item.id === loaded.conflict?.id ? ' data-conflict' : '') + '>' +
          '<legend>Правило ' + (index + 1) + '</legend><div class="xk-mihomo-wizard-fields">' +
          '<label class="xk-mihomo-profile-field">Тип<select data-key="type"' + inputClass + '>' +
          options(loaded.types, item.type) + '</select></label>' +
          '<label class="xk-mihomo-profile-field">' + (provider ? 'Набор правил' : 'Значение') + (provider
            ? '<select data-key="value"' + inputClass + '><option value="">Выберите набор</option>' + options(choices.providers, item.value) + '</select>'
            : '<input data-key="value" maxlength="256" value="' + escapeHtml(item.value) + '"' + inputClass + '>') + '</label>' +
          '<label class="xk-mihomo-profile-field">Цель<select data-key="target"' + inputClass + '>' +
          ruleTargets(item.target) + '</select></label>' +
          '<label class="xk-mihomo-profile-field">Место<select data-key="placement"' + inputClass + '>' +
          option('before-provider', 'До правил провайдера', !item.override_local && item.placement === 'before-provider') +
          option('before-final', 'Перед финальным правилом', item.placement === 'before-final') +
          option('override-local', 'Переопределить локальные маршруты', item.override_local) + '</select></label>' +
          '</div><div class="xk-mihomo-wizard-actions">' +
          '<label class="xk-mihomo-wizard-check"><input type="checkbox" data-key="enabled"' + (item.enabled ? ' checked' : '') + '> Включено</label>' +
          '<button type="button" class="btn-secondary" data-move="-1"' + (index === 0 ? ' disabled' : '') + '>Выше</button>' +
          '<button type="button" class="btn-secondary" data-move="1"' + (index === items.length - 1 ? ' disabled' : '') + '>Ниже</button>' +
          '<button type="button" class="btn-secondary" data-remove>Удалить</button></div></fieldset>';
      }).join('');
      add.disabled = addProvider.disabled = addGroup.disabled = busy || items.length >= 128;
    }
    list.oninput = event => {
      if (event.target.matches('[data-provider-search], [data-smart-search]')) {
        const needle = event.target.value.trim().toLowerCase();
        event.target.closest('fieldset')?.querySelectorAll('[data-provider-node-row], [data-smart-node-row]').forEach(row => {
          const name = row.querySelector('input').value;
          row.hidden = !!needle && !name.toLowerCase().includes(needle) && !row.textContent.toLowerCase().includes(needle);
        });
        return;
      }
      if (event.target.matches('[data-smart-key]')) {
        const item = items[event.target.closest('fieldset')?.dataset.index];
        if (!item) return;
        item[event.target.dataset.smartKey] = event.target.type === 'checkbox' ? event.target.checked : event.target.value;
        return;
      }
      const item = items[event.target.closest('fieldset')?.dataset.index];
      const key = event.target.dataset.key;
      if (!item) return;
      if (event.target.matches('[data-smart-node]')) {
        item.nodes = [...event.target.closest('fieldset').querySelectorAll('[data-smart-node]:checked')].map(input => input.value);
        return;
      }
      if (!key) return;
      const { value, checked } = event.target;
      if (key === 'placement') {
        item.override_local = value === 'override-local';
        item.placement = item.override_local ? 'before-provider' : value;
      } else {
        item[key] = key === 'enabled' ? checked : value;
        if (item.type === 'PROXY-GROUP' && key === 'value') {
          list.querySelectorAll('[data-key="target"]').forEach(select => {
            select.innerHTML = ruleTargets(items[select.closest('fieldset').dataset.index].target);
          });
        }
        if (item.type === 'PROXY-PROVIDER' && key === 'value') {
          render(Number(event.target.closest('fieldset').dataset.index));
          return;
        }
        if (key === 'type') {
          const index = event.target.closest('fieldset').dataset.index;
          item.value = '';
          render();
          list.querySelectorAll('fieldset')[index]?.querySelector('[data-key="value"]').focus();
        }
      }
    };
    list.onclick = event => {
      const button = event.target.closest('button:not(:disabled)');
      if (busy || !button) return;
      let fieldset = button.closest('fieldset');
      const index = Number(fieldset.dataset.index);
      const applyFilter = button.dataset.providerApply;
      if (applyFilter) {
        const selected = [...fieldset.querySelectorAll('[data-provider-node]:checked')].map(input => input.value).filter(Boolean);
        items[index][applyFilter] = selected.length ? '^(?:' + selected.map(regexLiteral).join('|') + ')$' : '';
        render(index);
        fieldset = list.querySelectorAll('fieldset')[index];
        fieldset?.querySelector('[data-provider-apply="' + applyFilter + '"]')?.focus();
        return;
      }
      const next = index + Number(button.dataset.move || 0);
      if (button.hasAttribute('data-remove')) items.splice(index, 1);
      else [items[index], items[next]] = [items[next], items[index]];
      const focusIndex = Math.min(next, items.length - 1);
      render(focusIndex);
      (list.querySelectorAll('fieldset')[focusIndex]?.querySelector('[data-key="type"]') || add).focus();
    };
    close.onclick = () => dialog.close();
    dialog.oncancel = event => { if (busy) event.preventDefault(); };
    dialog.onclose = () => (opener.isConnected ? opener : $(IDS.profilesHeader))?.focus();
    add.onclick = () => {
      items.push({ type: 'DOMAIN', value: '', target: 'REJECT', enabled: true, placement: 'before-provider', override_local: false });
      render(items.length - 1);
      list.lastElementChild.querySelector('[data-key="value"]').focus();
    };
    addProvider.onclick = () => {
      items.push({ type: 'PROXY-PROVIDER', value: '', filter: '', 'exclude-filter': '', 'exclude-type': '', enabled: true });
      render(items.length - 1);
      list.lastElementChild.querySelector('[data-key="value"]').focus();
    };
    addGroup.onclick = () => {
      items.push({ type: 'PROXY-GROUP', value: 'Smart VPN', nodes: [], provider: '', url: 'https://www.gstatic.com/generate_204', interval: 300, tolerance: 0, uselightgbm: false, enabled: true });
      render(items.length - 1);
      list.lastElementChild.querySelector('[data-key="value"]').focus();
    };
    copySave.onclick = async () => {
      if (!copyName.value.trim()) { copyName.focus(); return; }
      setBusy(true, copySave);
      showStatus('Сохраняем локальную копию…');
      try {
        await request('/local-copy', 'POST', { name: copyName.value.trim() });
        dialog.close();
        setStatus('Локальная копия профиля сохранена.', false);
        await MP.loadProfiles();
      } catch (error) {
        showStatus(error.message, true);
      } finally {
        setBusy(false);
      }
    };
    form.onsubmit = async event => {
      event.preventDefault();
      if (busy || !loaded) return;
      setBusy(true, save);
      const retryUpdate = !!loaded.conflict && !loaded.conflict.template;
      showStatus(retryUpdate ? 'Проверяем обновление подписки…' : 'Проверяем правила…');
      try {
        const result = await request('/own-rules', 'PUT', {
          revision: loaded.revision, rules: items, allow_disable: allowDisable.checked,
          retry_update: retryUpdate,
        });
        if (result.hot_applied && !isEditorDirty()) await loadLiveConfigIntoEditor();
        dialog.close();
        setStatus(result.draft ? 'Новая привязка сохранена. Повторите сборку шаблона.' : 'Свои правила сохранены.', false);
        await MP.loadProfiles();
        if (result.changed) await MP.loadBackups();
      } catch (error) {
        if (error.code === 'own_rule_disable_confirmation') confirmation.hidden = false;
        if (error.details && loaded.conflict) {
          loaded.conflict = error.details;
          render();
        }
        showStatus(error.message, true);
      } finally {
        setBusy(false);
      }
    };
    $('mihomo-own-rules-title').textContent = 'Свои правила · ' + name;
    get('export').href = url + '?download=1';
    list.replaceChildren();
    copy.hidden = confirmation.hidden = add.hidden = addProvider.hidden = addGroup.hidden = empty.hidden = true;
    allowDisable.checked = false;
    saveLabel.textContent = 'Сохранить правила';
    showStatus('Загружаем правила…');
    setBusy(true);
    dialog.showModal();
    try {
      loaded = await request('/own-rules');
      items = loaded.rules;
      if (loaded.conflict && !loaded.conflict.template) saveLabel.textContent = 'Сохранить и обновить';
      showStatus(loaded.conflict ? loaded.conflict.message + ' Выберите новую цель или отключите правило.' : '');
      if (loaded.profile_changed) {
        copyName.value = name.replace(/\.yaml$/, '') + '-local';
        copy.hidden = false;
      }
      add.hidden = false;
      addProvider.hidden = !(loaded.proxy_providers || []).length;
      addGroup.hidden = !loaded.smart_supported;
      render();
    } catch (error) {
      if (error.code === 'profile_edited') {
        copyName.value = name.replace(/\.yaml$/, '') + '-local';
        copy.hidden = false;
      }
      showStatus(error.message, true);
    } finally {
      setBusy(false);
    }
  }

  function attachProfilesHandlers() {
    const tbody = $(IDS.profilesList);
    if (!tbody) return;
    if (tbody.dataset && tbody.dataset.xkeenBound === '1') return;
    async function updateSubscription(name, body, refresh) {
      const res = await fetch('/api/mihomo/profiles/' + encodeURIComponent(name) + '/subscription' +
        (refresh ? '/refresh' : ''), {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.last_error || data.error || 'Ошибка обновления профиля.');
      if (data.changed) await MP.loadBackups();
      return data;
    }

    tbody.addEventListener('submit', async (event) => {
      const form = event.target.closest('form[data-action="subscription-interval"]');
      if (!form) return;
      event.preventDefault();
      const name = form.closest('tr')?.dataset.name;
      const button = form.querySelector('button');
      if (!name || button.disabled) return;
      button.disabled = true;
      try {
        await updateSubscription(name, { interval_hours: form.elements.interval_hours.value }, false);
        setStatus('Интервал автообновления сохранён.', false);
        await MP.loadProfiles();
      } catch (error) {
        setStatus(error.message, true);
      } finally {
        button.disabled = false;
      }
    });

    tbody.addEventListener('click', async (e) => {
      const btn = e.target.closest('button[data-action]');
      if (!btn) return;
      const tr = btn.closest('tr');
      const name = tr && tr.dataset.name;
      const action = btn.dataset.action;
      if (!name || !action) return;

      if (action === 'own-rules') {
        await editOwnRules(name, btn);
        return;
      }

      if (action === 'accept-subscription-address' || action === 'restore-subscription-address') {
        const accepting = action === 'accept-subscription-address';
        if (!(await confirmMihomoAction({
          title: accepting ? 'Проверить новый адрес?' : 'Вернуть прежний адрес?',
          message: 'Адрес профиля изменится после успешной загрузки и проверки подписки.',
        }))) return;
        btn.disabled = true;
        try {
          const res = await fetch('/api/mihomo/profiles/' + encodeURIComponent(name) + '/subscription/address', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ action: accepting ? 'accept' : 'restore' }),
          });
          const data = await res.json();
          if (!res.ok || !data.ok) throw new Error(data.last_error || data.error || 'Проверка адреса не прошла.');
          if (data.changed && name === _activeProfileName && !isEditorDirty()) await loadLiveConfigIntoEditor();
          setStatus(accepting ? 'Новый адрес сохранён.' : 'Прежний адрес восстановлен.', false);
          await MP.loadProfiles();
        } catch (error) {
          setStatus(error.message, true);
        } finally {
          btn.disabled = false;
        }
        return;
      }

      if (action === 'refresh-subscription' || action === 'toggle-subscription') {
        if (btn.disabled) return;
        const refresh = action === 'refresh-subscription';
        btn.disabled = true;
        try {
          const data = await updateSubscription(name, refresh ? {} : { enabled: tr.dataset.subscriptionEnabled !== '1' }, refresh);
          if (data.changed && name === _activeProfileName && !isEditorDirty()) await loadLiveConfigIntoEditor();
          const status = refresh
            ? (data.changed ? 'Профиль обновлён.' : 'Профиль проверен.')
            : (data.enabled ? 'Автообновление включено.' : 'Автообновление приостановлено.');
          setStatus(status, false);
          await MP.loadProfiles();
        } catch (error) {
          setStatus(error.message, true);
          await MP.loadProfiles();
        } finally {
          btn.disabled = false;
        }
        return;
      }

      if (action === 'load') {
        try {
          const res = await fetch('/api/mihomo/profiles/' + encodeURIComponent(name));
          const text = await res.text();
          if (!res.ok) {
            setStatus('Ошибка загрузки профиля ' + name, true);
            return;
          }
          setEditorText(text);
          setStatus('Профиль ' + name + ' загружен в редактор.', false);
          refreshEditorIfAny();
        } catch (err) {
          console.error(err);
          setStatus('Ошибка загрузки профиля.', true);
        }
        return;
      }

      if (action === 'activate') {
        if (!(await confirmDiscardDirtyEditorChanges({
          title: 'Активировать профиль',
          message: 'Активировать профиль ' + name + '? Несохранённые изменения в редакторе будут потеряны, а config.yaml будет заменён содержимым профиля.',
          okText: 'Активировать',
          cancelText: 'Отмена',
        }))) return;

        try {
          const status = await activateProfile(name);
          const message = !status.restarted
            ? 'Профиль выбран, но панель не подтвердила перезапуск.'
            : !status.editorSynced
              ? 'Профиль активирован. Загрузите config.yaml в редактор повторно.'
              : 'Профиль ' + name + ' активирован.';
          setStatus(message, !status.restarted || !status.editorSynced);
        } catch (err) {
          console.error(err);
          setStatus(err.message || 'Ошибка активации профиля.', true);
        }
        return;
      }

      if (action === 'delete') {
        const ok = await confirmAction({
          title: 'Удалить профиль',
          message: 'Удалить профиль ' + name + '?',
          okText: 'Удалить',
          cancelText: 'Отменить',
          danger: true,
        }, 'Удалить профиль ' + name + '?');
        if (!ok) return;

        try {
          const res = await fetch('/api/mihomo/profiles/' + encodeURIComponent(name), { method: 'DELETE' });
          const data = await res.json().catch(() => ({}));
          if (!res.ok || data.error) {
            setStatus(data.error || 'Ошибка удаления профиля.', true);
            return;
          }
          setStatus('Профиль ' + name + ' удалён.', false);
          await MP.loadProfiles();
        } catch (err) {
          console.error(err);
          setStatus('Ошибка удаления профиля.', true);
        }
      }
    });
    if (tbody.dataset) tbody.dataset.xkeenBound = '1';
  }

  function attachBackupsHandlers() {
    const tbody = $(IDS.backupsList);
    if (!tbody) return;
    if (tbody.dataset && tbody.dataset.xkeenBound === '1') return;
    tbody.addEventListener('click', async (e) => {
      const btn = e.target.closest('button[data-action]');
      if (!btn || btn.disabled) return;
      const tr = btn.closest('tr');
      const filename = tr && tr.dataset.filename;
      const action = btn.dataset.action;
      if (!filename || !action) return;

      if (action === 'preview') {
        try {
          const res = await fetch('/api/mihomo/backups/' + encodeURIComponent(filename));
          const text = await res.text();
          if (!res.ok) {
            setStatus('Ошибка загрузки бэкапа ' + filename, true);
            return;
          }
          setEditorText(text);
          const info = parseBackupFilename(filename);
          let msg = 'Бэкап';
          if (info.profile) msg += ' профиля ' + info.profile;
          else msg += ' ' + filename;
          if (info.created instanceof Date && !Number.isNaN(info.created.getTime())) {
            try { msg += ' от ' + info.created.toLocaleString(); } catch (e) {}
          }
          msg += ' загружен в редактор (не применён).';
          setStatus(msg, false);
          refreshEditorIfAny();
        } catch (err) {
          console.error(err);
          setStatus('Ошибка загрузки бэкапа.', true);
        }
        return;
      }

      if (action === 'restore') {
        if (!(await confirmDiscardDirtyEditorChanges({
          title: 'Восстановить бэкап',
          message: 'Восстановление из бэкапа заменит текущее содержимое редактора. Несохранённые изменения будут потеряны.',
          okText: 'Продолжить',
          cancelText: 'Отмена',
        }))) return;

        const restoreMessage = 'Восстановить конфиг и свои правила из бэкапа ' + filename + '?';
        const ok = await confirmAction({
          title: 'Восстановить бэкап',
          message: restoreMessage,
          okText: 'Восстановить',
          cancelText: 'Отменить',
          danger: true,
        }, restoreMessage);
        if (!ok) return;
        try {
          const res = await fetch('/api/mihomo/backups/' + encodeURIComponent(filename) + '/restore', { method: 'POST' });
          const data = await res.json().catch(() => ({}));
          if (!res.ok || data.error) {
            setStatus(data.error || 'Ошибка восстановления бэкапа.', true);
            return;
          }
          let msg = 'Бэкап ' + filename + ' восстановлен.';
          setStatus(msg, false, !!(data && data.restarted));
          const syncResult = await loadLiveConfigIntoEditor();
          if (syncResult.ok) {
            if (!data.restarted) {
              setStatus('Бэкап ' + filename + ' восстановлен. Перезапуск не выполнен автоматически.', false);
            }
          } else {
            setStatus('Бэкап ' + filename + ' восстановлен, но редактор не удалось обновить. Загрузите config.yaml ещё раз.', true);
          }
          try { if (data.restarted) refreshRestartLog(); } catch (e) {}
        } catch (err) {
          console.error(err);
          setStatus('Ошибка восстановления бэкапа.', true);
        }
        return;
      }

      if (action === 'delete') {
        const ok = await confirmAction({
          title: 'Удалить бэкап',
          message: 'Удалить бэкап ' + filename + '? Это действие необратимо.',
          okText: 'Удалить',
          cancelText: 'Отменить',
          danger: true,
        }, 'Удалить бэкап ' + filename + '? Это действие необратимо.');
        if (!ok) return;
        try {
          const res = await fetch('/api/mihomo/backups/' + encodeURIComponent(filename), { method: 'DELETE' });
          const data = await res.json().catch(() => null);
          if (!res.ok || (data && data.error)) {
            setStatus((data && data.error) || 'Ошибка удаления бэкапа.', true);
            return;
          }
          setStatus('Бэкап ' + filename + ' удалён.', false);
          await MP.loadBackups();
        } catch (err) {
          console.error(err);
          setStatus('Ошибка удаления бэкапа.', true);
        }
      }
    });
    if (tbody.dataset) tbody.dataset.xkeenBound = '1';
  }

  // ---------- Init / wiring ----------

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

  MP.init = function init() {
    const root = $(IDS.view) || document.body;
    const ta = $(IDS.textarea);
    if (!ta) return; // not on this page

    if (_inited || (root.dataset && root.dataset.xkeenMihomoPanelInited === '1')) return;
    _inited = true;
    if (root.dataset) root.dataset.xkeenMihomoPanelInited = '1';
    try { wireMihomoUiSettingsSyncOnce(); } catch (e) {}
    try { wireMihomoConfigChangeSyncOnce(); } catch (e) {}

    const finishInit = () => {
      initEditorToolbarMenu('mihomo');
      wireButton('mihomo-fullscreen-btn', () => toggleEditorFullscreen(getSharedEditor()));
      ensureEditor();
      void ensureMihomoSchemaDocument().catch(() => null);
      try { initEngineToggle(); } catch (e) {}
      try { syncHeaderFsButton(_engine); } catch (e) {}
      try { bindViewStateTracking(); } catch (e2) {}
      try { wireMihomoCardToggle(); } catch (e3) {}
      try { wireValidationModal(); } catch (e4) {}

      // Main actions
      wireButton(IDS.btnLoad, () => MP.loadConfig());
      wireButton(IDS.btnSave, () => MP.saveConfig());
      wireButton(IDS.btnFormatYaml, () => MP.formatYamlFromEditor());
      wireButton(IDS.btnValidate, () => MP.validateFromEditor());
      wireButton(IDS.btnSaveRestart, () => MP.saveAndRestart());
      wireButton(IDS.btnOpenZashboardUi, () => MP.openZashboardUi());

      // Templates
      wireButton(IDS.tplRefresh, () => MP.loadTemplatesList());
      wireButton(IDS.tplLoad, () => MP.loadSelectedTemplateToEditor());
      wireButton(IDS.tplSaveFromEditor, () => MP.saveEditorAsTemplate());

      // Template select: auto-load on change (with overwrite confirmation if there are unsaved edits).
      const tplSel = $(IDS.tplSelect);
      if (tplSel && (!tplSel.dataset || tplSel.dataset.xkeenAutoLoad !== '1')) {
        _lastTemplateSelectValue = String(tplSel.value || '');
        tplSel.addEventListener('change', async () => {
          const next = String(tplSel.value || '');
          const prev = _lastTemplateSelectValue;
          if (!next) {
            _lastTemplateSelectValue = '';
            return;
          }

          if (isEditorDirty()) {
            const msg = 'Заменить содержимое редактора шаблоном “' + next + '”? Несохранённые изменения будут потеряны.';
            const ok = await confirmAction({
              title: 'Загрузить шаблон',
              message: msg,
              okText: 'Загрузить',
              cancelText: 'Отмена',
              danger: true,
            }, msg);

            if (!ok) {
              try { tplSel.value = prev; } catch (e) {}
              return;
            }
          }

          const loaded = await MP.loadSelectedTemplateToEditor({ confirmDirty: false });
          if (!loaded) {
            try { tplSel.value = prev; } catch (e) {}
            return;
          }
          _lastTemplateSelectValue = next;
          try {
            const d = (tplSel && tplSel.closest) ? tplSel.closest('details') : null;
            if (d && d.classList && d.classList.contains('xk-mihomo-menu')) d.open = false;
          } catch (e) {}
        });
        if (tplSel.dataset) tplSel.dataset.xkeenAutoLoad = '1';
      }

      // Auto-close the compact ⋯ menu after clicking an action button (keeps UI tidy).
      try {
        const details = document.querySelector('details.xk-mihomo-menu');
        const panel = details ? details.querySelector('.xk-mihomo-menu-panel') : null;
        if (details && panel && !(details.dataset && details.dataset.xkAutoClose === '1')) {
          panel.addEventListener('click', (e) => {
            const btn = e.target && e.target.closest ? e.target.closest('button') : null;
            if (!btn) return;
            try { details.open = false; } catch (e2) {}
          });
          if (details.dataset) details.dataset.xkAutoClose = '1';
        }
      } catch (e) {}

      // Profiles panel toggler
      const header = $(IDS.profilesHeader);
      const panel = $(IDS.profilesPanel);
      if (header && panel && (!header.dataset || header.dataset.xkeenWired !== '1')) {
        let refresh;
        header.addEventListener('click', async (e) => {
          e.preventDefault();
          const open = header.getAttribute('aria-expanded') !== 'true';
          setDisclosureDisplay(panel, header, open);
          header.setAttribute('aria-expanded', String(open));
          if (open && !refresh) {
            refresh = MP.loadProfiles().then(() => MP.loadBackups());
            try { await refresh; } finally { refresh = null; }
          }
        });
        header.addEventListener('keydown', (event) => {
          if (event.key !== 'Enter' && event.key !== ' ') return;
          event.preventDefault();
          header.click();
        });
        if (header.dataset) header.dataset.xkeenWired = '1';
      }

      wireButton(IDS.profilesRefresh, async () => {
        setStatus('Обновляю список профилей…', false);
        const ok = await MP.loadProfiles();
        setStatus(ok ? 'Список профилей обновлён.' : 'Ошибка загрузки профилей.', !ok);
      });

      wireButton(IDS.backupsRefresh, async () => {
        setStatus('Обновляю список бэкапов…', false);
        const ok = await MP.loadBackups();
        setStatus(ok ? 'Список бэкапов обновлён.' : 'Ошибка загрузки бэкапов.', !ok);
      });

      attachProfileWizard();
      wireButton(IDS.backupsCleanBtn, () => MP.cleanBackups());

      const filter = $(IDS.backupsActiveOnly);
      if (filter && (!filter.dataset || filter.dataset.xkeenWired !== '1')) {
        filter.addEventListener('change', () => {
          MP.loadBackups();
        });
        if (filter.dataset) filter.dataset.xkeenWired = '1';
      }

      attachProfilesHandlers();
      attachBackupsHandlers();
      // The editor can finish mounting before or after the first config tab click.
      const loadInitialData = () => {
        if (_configReloadPending) {
          void reloadFromDiskIfClean().catch(() => {});
        } else if (hasInitialMihomoConfig()) {
          void MP.loadConfig({ notify: false });
        } else {
          setEditorTextClean('');
          setStatus('config.yaml пока не создан. Открыт пустой редактор.', false, true);
        }
        if (!_templatesLoaded) void MP.loadTemplatesList({ silent: true });
      };
      if (document.getElementById('mihomo-clash-panel-config')?.hidden) {
        document.addEventListener('xkeen:mihomo-config-subview-shown', loadInitialData, { once: true });
      } else {
        loadInitialData();
      }
    };

    try {
      Promise.resolve(ensureEditorRuntime('codemirror', {
        mode: 'yaml',
        search: true,
        fold: true,
        fullscreen: true,
        rulers: true,
        autoCloseBrackets: true,
        trailingSpace: true,
        comments: true,
      }))
        .then((runtime) => {
          if (runtime && typeof runtime.ensureAssets === 'function') {
            return runtime.ensureAssets({
              mode: 'yaml',
              search: true,
              fold: true,
              fullscreen: true,
              rulers: true,
              autoCloseBrackets: true,
              trailingSpace: true,
              comments: true,
            });
          }
          return null;
        })
        .catch(() => null)
        .finally(finishInit);
      return;
    } catch (e) {}

    finishInit();
  };

  MP.getEditorText = getEditorText;
  MP.setEditorText = setEditorText;
  MP.refreshEditor = refreshEditorIfAny;
  MP.reloadFromDiskIfClean = reloadFromDiskIfClean;
  MP.markConfigChanged = markConfigChanged;
  MP.markEditorClean = markEditorClean;
  MP.isEditorDirty = isEditorDirty;
  MP.getActiveProfileName = () => _activeProfileName || '';
})();

export function getMihomoPanelApi() {
  try {
    if (mihomoPanelModuleApi && typeof mihomoPanelModuleApi.init === 'function') return mihomoPanelModuleApi;
  } catch (error) {
    console.error(error);
  }
  return null;
}

function callMihomoPanelApi(method, ...args) {
  const api = getMihomoPanelApi();
  if (!api || typeof api[method] !== 'function') return null;
  return api[method](...args);
}

export function initMihomoPanel(...args) {
  return callMihomoPanelApi('init', ...args);
}

export function loadMihomoPanel(...args) {
  return callMihomoPanelApi('loadConfig', ...args);
}

export function onShowMihomoPanel(...args) {
  return callMihomoPanelApi('refreshEditor', ...args);
}

export function reloadMihomoPanelFromDiskIfClean(...args) {
  return callMihomoPanelApi('reloadFromDiskIfClean', ...args);
}

export function markMihomoPanelConfigChanged(...args) {
  return callMihomoPanelApi('markConfigChanged', ...args);
}

export function saveMihomoPanel(...args) {
  return callMihomoPanelApi('saveConfig', ...args);
}

export function saveAndRestartMihomoPanel(...args) {
  return callMihomoPanelApi('saveAndRestart', ...args);
}

export function validateMihomoPanel(...args) {
  return callMihomoPanelApi('validateFromEditor', ...args);
}

export function formatMihomoPanelYaml(...args) {
  return callMihomoPanelApi('formatYamlFromEditor', ...args);
}

export function loadMihomoTemplatesList(...args) {
  return callMihomoPanelApi('loadTemplatesList', ...args);
}

export function saveMihomoEditorAsTemplate(...args) {
  return callMihomoPanelApi('saveEditorAsTemplate', ...args);
}

export function loadSelectedMihomoTemplate(...args) {
  return callMihomoPanelApi('loadSelectedTemplateToEditor', ...args);
}

export function loadMihomoProfiles(...args) {
  return callMihomoPanelApi('loadProfiles', ...args);
}

export function loadMihomoBackups(...args) {
  return callMihomoPanelApi('loadBackups', ...args);
}

export function createMihomoProfileFromEditor(...args) {
  return callMihomoPanelApi('createProfileFromEditor', ...args);
}

export function cleanMihomoBackups(...args) {
  return callMihomoPanelApi('cleanBackups', ...args);
}

export function openMihomoZashboardUi(...args) {
  return callMihomoPanelApi('openZashboardUi', ...args);
}

export function getMihomoPanelEditorText(...args) {
  return callMihomoPanelApi('getEditorText', ...args);
}

export function setMihomoPanelEditorText(...args) {
  return callMihomoPanelApi('setEditorText', ...args);
}

export function isMihomoPanelEditorDirty(...args) {
  return callMihomoPanelApi('isEditorDirty', ...args);
}

export function markMihomoPanelEditorClean(...args) {
  return callMihomoPanelApi('markEditorClean', ...args);
}

export function disposeMihomoPanel(...args) {
  return callMihomoPanelApi('dispose', ...args);
}

export const mihomoPanelApi = Object.freeze({
  get: getMihomoPanelApi,
  init: initMihomoPanel,
  load: loadMihomoPanel,
  onShow: onShowMihomoPanel,
  save: saveMihomoPanel,
  saveAndRestart: saveAndRestartMihomoPanel,
  validate: validateMihomoPanel,
  formatYaml: formatMihomoPanelYaml,
  loadTemplatesList: loadMihomoTemplatesList,
  saveEditorAsTemplate: saveMihomoEditorAsTemplate,
  loadSelectedTemplateToEditor: loadSelectedMihomoTemplate,
  loadProfiles: loadMihomoProfiles,
  loadBackups: loadMihomoBackups,
  createProfileFromEditor: createMihomoProfileFromEditor,
  cleanBackups: cleanMihomoBackups,
  openZashboardUi: openMihomoZashboardUi,
  getEditorText: getMihomoPanelEditorText,
  setEditorText: setMihomoPanelEditorText,
  reloadFromDiskIfClean: reloadMihomoPanelFromDiskIfClean,
  markConfigChanged: markMihomoPanelConfigChanged,
  isEditorDirty: isMihomoPanelEditorDirty,
  markEditorClean: markMihomoPanelEditorClean,
  dispose: disposeMihomoPanel,
});
