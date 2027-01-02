let brandingPrefsModuleApi = null;

(() => {
  'use strict';

  window.XKeen = window.XKeen || {};
  const XK = window.XKeen;
  const Feature = brandingPrefsModuleApi || {};
  brandingPrefsModuleApi = Feature;

  function byId(id) { return document.getElementById(id); }

  function normalizeToastKind(value, fallback) {
    const kind = String(value || fallback || 'info').trim().toLowerCase();
    if (kind === 'error' || kind === 'warning' || kind === 'success' || kind === 'info') return kind;
    return 'info';
  }

  function toast(msg, kindOrError) {
    const kind = (typeof kindOrError === 'string')
      ? normalizeToastKind(kindOrError, 'info')
      : (kindOrError ? 'error' : 'info');
    try {
      // Prefer unified toast API if present.
      if (typeof window.toast === 'function') return window.toast(String(msg || ''), kind);
      if (typeof window.showToast === 'function') return window.showToast(String(msg || ''), kind);
      if (XK && XK.ui && typeof XK.ui.toast === 'function') return XK.ui.toast(String(msg || ''), kind);
      if (XK && XK.ui && typeof XK.ui.showToast === 'function') return XK.ui.showToast(String(msg || ''), kind);
    } catch (e) {}
    try { console.log('[xkeen]', msg); } catch (e) {}
  }

  function writeStatus(msg, isErr) {
    const el = byId('dt-branding-status');
    if (!el) return;
    el.textContent = msg ? String(msg) : '';
    try { el.style.color = isErr ? 'var(--sem-error, #fca5a5)' : ''; } catch (e) {}
  }

  function setStatus(msg, isErr) {
    writeStatus(msg, isErr);
  }

  function buildConfirmText(options) {
    const opts = (options && typeof options === 'object') ? options : {};
    const message = String(opts.message || opts.text || opts.body || 'Continue?').trim() || 'Continue?';
    const details = Array.isArray(opts.details)
      ? opts.details.map((item) => String(item || '').trim()).filter(Boolean).join('\n')
      : String(opts.details || '').trim();
    return details ? (message + '\n\n' + details) : message;
  }

  async function confirmAction(options) {
    const opts = (options && typeof options === 'object') ? options : {};
    if (XK && XK.ui && typeof XK.ui.confirm === 'function') {
      return !!(await XK.ui.confirm(opts));
    }
    const ok = window.confirm(buildConfirmText(opts));
    if (!ok && opts.cancelMessage) toast(opts.cancelMessage, opts.cancelKind || 'info');
    return !!ok;
  }

  function isDataUrl(s) {
    return typeof s === 'string' && s.trim().toLowerCase().startsWith('data:')
  }

  function setPreview(imgEl, src) {
    if (!imgEl) return;
    const v = String(src || '').trim();
    if (!v) {
      imgEl.src = '';
      imgEl.classList.add('hidden');
      return;
    }
    imgEl.src = v;
    imgEl.classList.remove('hidden');
  }

  function readAsDataURL(file) {
    return new Promise((resolve, reject) => {
      try {
        const fr = new FileReader();
        fr.onload = () => resolve(String(fr.result || ''));
        fr.onerror = () => reject(fr.error || new Error('File read error'));
        fr.readAsDataURL(file);
      } catch (e) {
        reject(e);
      }
    });
  }

  let _logoSrc = '';
  let _faviconSrc = '';

  function syncFormFromPrefs(prefs) {
    const p = prefs || {};
    const titleEl = byId('dt-branding-title');
    const logoUrlEl = byId('dt-branding-logo-url');
    const favUrlEl = byId('dt-branding-favicon-url');
    const logoPrev = byId('dt-branding-logo-preview');
    const favPrev = byId('dt-branding-favicon-preview');

    if (titleEl) titleEl.value = (p.title || '');
    const showHeaderLogo = byId('dt-branding-show-header-logo');
    if (showHeaderLogo) {
      showHeaderLogo.checked = p.showHeaderLogo === true;
      showHeaderLogo.disabled = false;
    }

    // Avoid dumping big data: URIs into inputs.
    if (logoUrlEl) {
      const v = String(p.logoSrc || '').trim();
      logoUrlEl.value = (v && !v.startsWith('data:')) ? v : '';
      if (v && v.startsWith('data:')) logoUrlEl.placeholder = '[uploaded data URI]';
      else logoUrlEl.placeholder = 'https://... или data:image/...';
    }

    if (favUrlEl) {
      const v = String(p.faviconSrc || '').trim();
      favUrlEl.value = (v && !v.startsWith('data:')) ? v : '';
      if (v && v.startsWith('data:')) favUrlEl.placeholder = '[uploaded data URI]';
      else favUrlEl.placeholder = 'https://... или data:image/...';
    }

    _logoSrc = String(p.logoSrc || '').trim();
    _faviconSrc = String(p.faviconSrc || '').trim();

    setPreview(logoPrev, _logoSrc);
    setPreview(favPrev, _faviconSrc);

    // Tab rename inputs
    const wrap = byId('dt-branding-tab-rename');
    const mp = (p && p.tabRename) ? p.tabRename : {};
    if (wrap) {
      wrap.querySelectorAll('input.dt-rename-input[data-tab-key]').forEach((inp) => {
        const k = inp.dataset ? String(inp.dataset.tabKey || '').trim() : '';
        const v = (k && mp && typeof mp[k] === 'string') ? String(mp[k]).trim() : '';
        inp.value = v;
      });
    }
  }

  async function loadFromRouter() {
    if (!window.fetch) return null;
    try {
      const r = await fetch('/api/devtools/branding', { method: 'GET', cache: 'no-store' });
      if (!r.ok) return null;
      const j = await r.json().catch(() => ({}));
      if (!j || typeof j !== 'object') return null;
      const cfg = j.config || j;
      return cfg;
    } catch (e) {
      return null;
    }
  }

  function gatherPrefs() {
    const branding = XK.ui && XK.ui.branding;
    const base = branding ? branding.load() : {};

    const title = String((byId('dt-branding-title') && byId('dt-branding-title').value) || '').trim();

    const logoUrlEl = byId('dt-branding-logo-url');
    const favUrlEl = byId('dt-branding-favicon-url');

    const logoSrc = (logoUrlEl && String(logoUrlEl.value || '').trim()) || _logoSrc || '';
    const faviconSrc = (favUrlEl && String(favUrlEl.value || '').trim()) || _faviconSrc || '';

    const tabRename = {};
    const wrap = byId('dt-branding-tab-rename');
    if (wrap) {
      const inputs = Array.from(wrap.querySelectorAll('input.dt-rename-input[data-tab-key]'));
      const shown = new Set(inputs.map((inp) => (inp.dataset ? String(inp.dataset.tabKey || '').trim() : '')));
      // Tabs of modules this profile lacks have no field here; their names
      // stay saved for the day the module is installed again.
      const saved = (base && base.tabRename && typeof base.tabRename === 'object') ? base.tabRename : {};
      Object.keys(saved).forEach((k) => {
        if (!shown.has(k) && typeof saved[k] === 'string' && saved[k].trim()) tabRename[k] = saved[k];
      });
      inputs.forEach((inp) => {
        const k = inp.dataset ? String(inp.dataset.tabKey || '').trim() : '';
        const v = String(inp.value || '').trim();
        if (!k) return;
        if (!v) return;
        tabRename[k] = v;
      });
    }

    return {
      ...base,
      title,
      showHeaderLogo: byId('dt-branding-show-header-logo')?.checked ?? base.showHeaderLogo,
      logoSrc,
      faviconSrc,
      tabRename,
    };
  }

  async function wire() {
    const branding = (XK.ui && XK.ui.branding) ? XK.ui.branding : null;

    // Fallback implementation (in case branding.js isn't loaded for some reason).
    const FALLBACK_KEY = 'xkeen-branding-cache-v1';

    function metaCsrf() {
      try {
        const el = document.querySelector('meta[name="csrf-token"]');
        return (el && el.getAttribute('content')) ? String(el.getAttribute('content') || '') : '';
      } catch (e) { return ''; }
    }

    function normalize(raw) {
      const o = (raw && typeof raw === 'object' && !Array.isArray(raw)) ? raw : {};
      const tab = (o.tabRename && typeof o.tabRename === 'object' && !Array.isArray(o.tabRename)) ? o.tabRename : {};
      const tabRename = {};
      try {
        Object.keys(tab).forEach((k) => {
          const kk = String(k || '').trim();
          const vv = String(tab[k] || '').trim();
          if (!kk || !vv) return;
          tabRename[kk] = vv;
        });
      } catch (e) {}
      return {
        title: String(o.title || '').trim(),
        showHeaderLogo: o.showHeaderLogo === true,
        logoSrc: String(o.logoSrc || '').trim(),
        faviconSrc: String(o.faviconSrc || '').trim(),
        tabRename,
      };
    }

    function saveCache(cfg) {
      try {
        const key = (branding && branding.KEY) ? branding.KEY : FALLBACK_KEY;
        localStorage.setItem(key, JSON.stringify(normalize(cfg)));
      } catch (e) {}
    }

    function applyFallback(cfg) {
      // If the proper module exists, use it.
      try {
        if (branding && typeof branding.apply === 'function') {
          branding.apply(cfg);
          return;
        }
      } catch (e) {}

      // Best-effort: update the visible top tabs on the panel page (if present).
      try {
        const mp = (cfg && cfg.tabRename) ? cfg.tabRename : {};
        const container = document.querySelector('.top-tabs.header-tabs');
        if (container) {
          Array.from(container.querySelectorAll('.top-tab-btn')).forEach((btn) => {
            const view = btn && btn.dataset && btn.dataset.view ? String(btn.dataset.view) : '';
            const key = view ? ('view:' + view) : (btn && btn.id ? ('id:' + String(btn.id)) : '');
            const next = (key && mp && typeof mp[key] === 'string') ? String(mp[key] || '').trim() : '';
            if (next) {
              try { btn.textContent = next; } catch (e2) {}
            }
          });
        }
      } catch (e) {}
    }

    async function saveToRouter(cfg) {
      if (!window.fetch) return { ok: false, error: 'fetch_unavailable', config: cfg };
      try {
        const headers = { 'Content-Type': 'application/json' };
        const tok = metaCsrf();
        if (tok) headers['X-CSRF-Token'] = tok;
        const r = await fetch('/api/devtools/branding', {
          method: 'POST',
          headers,
          body: JSON.stringify({ config: normalize(cfg) }),
        });
        const j = await r.json().catch(() => ({}));
        if (!r.ok || !j || j.ok === false) throw new Error((j && j.error) ? String(j.error) : 'save_failed');
        return { ok: true, config: (j && j.config) ? j.config : cfg, version: j.version || 0 };
      } catch (e) {
        return { ok: false, error: (e && e.message) ? e.message : String(e), config: cfg };
      }
    }

    async function resetOnRouter() {
      if (!window.fetch) return { ok: false, error: 'fetch_unavailable' };
      try {
        const headers = { 'Content-Type': 'application/json' };
        const tok = metaCsrf();
        if (tok) headers['X-CSRF-Token'] = tok;
        const r = await fetch('/api/devtools/branding/reset', { method: 'POST', headers, body: '{}' });
        const j = await r.json().catch(() => ({}));
        if (!r.ok || !j || j.ok === false) throw new Error((j && j.error) ? String(j.error) : 'reset_failed');
        return { ok: true, config: (j && j.config) ? j.config : {}, version: j.version || 0 };
      } catch (e) {
        return { ok: false, error: (e && e.message) ? e.message : String(e) };
      }
    }

    const titleEl = byId('dt-branding-title');

    const logoUploadBtn = byId('dt-branding-logo-upload-btn');
    const logoClearBtn = byId('dt-branding-logo-clear');
    const logoFileEl = byId('dt-branding-logo-file');
    const logoUrlEl = byId('dt-branding-logo-url');
    const logoPrev = byId('dt-branding-logo-preview');

    const favUploadBtn = byId('dt-branding-favicon-upload-btn');
    const favClearBtn = byId('dt-branding-favicon-clear');
    const favFileEl = byId('dt-branding-favicon-file');
    const favUrlEl = byId('dt-branding-favicon-url');
    const favPrev = byId('dt-branding-favicon-preview');

    const saveBtn = byId('dt-branding-save');
    const resetBtn = byId('dt-branding-reset');

    async function syncFromSource() {
      try {
        if (branding && typeof branding.refreshFromRouter === 'function') {
          await branding.refreshFromRouter();
          syncFormFromPrefs(branding.load());
        } else {
          const cfg = await loadFromRouter();
          syncFormFromPrefs(cfg || {});
          saveCache(cfg || {});
          applyFallback(cfg || {});
        }
      } catch (e) {
        try { syncFormFromPrefs((branding && branding.load) ? branding.load() : {}); } catch (e2) {}
      }
    }

    await syncFromSource();

    const onUrlChange = () => {
      _logoSrc = (logoUrlEl && String(logoUrlEl.value || '').trim()) || _logoSrc;
      _faviconSrc = (favUrlEl && String(favUrlEl.value || '').trim()) || _faviconSrc;
      setPreview(logoPrev, _logoSrc);
      setPreview(favPrev, _faviconSrc);
    };

    if (logoUrlEl) {
      logoUrlEl.addEventListener('input', onUrlChange);
      logoUrlEl.addEventListener('change', onUrlChange);
    }
    if (favUrlEl) {
      favUrlEl.addEventListener('input', onUrlChange);
      favUrlEl.addEventListener('change', onUrlChange);
    }

    // File pickers: avoid programmatic input.click() — some embedded WebViews block it.
    // We use <label for="..."> in the template; here we only reset input.value so re-selecting the same file triggers change.
    function wireFileLabel(labelEl, fileEl) {
      if (!labelEl || !fileEl) return;
      const reset = () => { try { fileEl.value = ''; } catch (e) {} };
      // Reset before the OS dialog opens.
      labelEl.addEventListener('pointerdown', reset);
      labelEl.addEventListener('mousedown', reset);
      // Keyboard accessibility: open on Enter/Space.
      labelEl.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          reset();
          try { fileEl.click(); } catch (err) {}
        }
      });
    }

    wireFileLabel(logoUploadBtn, logoFileEl);
    wireFileLabel(favUploadBtn, favFileEl);

    if (logoClearBtn) {
      logoClearBtn.addEventListener('click', () => {
        _logoSrc = '';
        if (logoUrlEl) {
          logoUrlEl.value = '';
          logoUrlEl.placeholder = 'https://... или data:image/...';
        }
        try { if (logoFileEl) logoFileEl.value = ''; } catch (e) {}
        setPreview(logoPrev, '');
        setStatus('Logo: cleared');
      });
    }

    if (favClearBtn) {
      favClearBtn.addEventListener('click', () => {
        _faviconSrc = '';
        if (favUrlEl) {
          favUrlEl.value = '';
          favUrlEl.placeholder = 'https://... или data:image/...';
        }
        try { if (favFileEl) favFileEl.value = ''; } catch (e) {}
        setPreview(favPrev, '');
        setStatus('Favicon: cleared');
      });
    }

    if (logoFileEl) {
      logoFileEl.addEventListener('change', async () => {
        const f = logoFileEl.files && logoFileEl.files[0];
        if (!f) return;
        try {
          const dataUrl = await readAsDataURL(f);
          _logoSrc = String(dataUrl || '').trim();
          if (logoUrlEl) {
            logoUrlEl.value = '';
            logoUrlEl.placeholder = '[uploaded data URI]';
          }
          setPreview(logoPrev, _logoSrc);
          setStatus('Logo: uploaded');
        } catch (e) {
          setStatus('Logo upload failed: ' + (e && e.message ? e.message : String(e)), true);
        }
      });
    }

    if (favFileEl) {
      favFileEl.addEventListener('change', async () => {
        const f = favFileEl.files && favFileEl.files[0];
        if (!f) return;
        try {
          const dataUrl = await readAsDataURL(f);
          _faviconSrc = String(dataUrl || '').trim();
          if (favUrlEl) {
            favUrlEl.value = '';
            favUrlEl.placeholder = '[uploaded data URI]';
          }
          setPreview(favPrev, _faviconSrc);
          setStatus('Favicon: uploaded');
        } catch (e) {
          setStatus('Favicon upload failed: ' + (e && e.message ? e.message : String(e)), true);
        }
      });
    }

    if (saveBtn) {
      saveBtn.addEventListener('click', async () => {
        try {
          const next = gatherPrefs();
          let res = null;

          if (branding && typeof branding.save === 'function') {
            res = await branding.save(next);
          } else {
            // Fallback: POST directly, but still keep local cache so the UI can reflect changes.
            const r = await saveToRouter(next);
            const cfg = normalize((r && r.config) ? r.config : next);
            saveCache(cfg);
            applyFallback(cfg);
            syncFormFromPrefs(cfg);
            res = r;
          }

          if (res && res.ok) {
            setStatus('Брендинг сохранён на роутере');
            toast('Брендинг сохранён', 'success');
          } else {
            setStatus('Сохранено локально (не удалось записать на роутере): ' + (res && res.error ? res.error : 'error'), true);
            toast('Сохранено локально, но запись на роутер не подтвердилась', 'warning');
          }
          return;

          if (res && res.ok) {
            setStatus('Брендинг сохранён на роутере');
            toast('Брендинг сохранён');
          } else {
            setStatus('Сохранено локально (не удалось записать на роутере): ' + (res && res.error ? res.error : 'error'), true);
            toast('Сохранено локально (ошибка записи)', true);
          }
        } catch (e) {
          setStatus('Save failed: ' + (e && e.message ? e.message : String(e)), true);
          toast('Save failed', true);
        }
      });
    }

    if (resetBtn) {
      resetBtn.addEventListener('click', async () => {
        try {
          const confirmReset = await confirmAction({
            title: 'Сбросить брендинг',
            message: 'Сбросить брендинг на роутере?',
            details: [
              'Будут очищены глобальные branding-настройки на роутере.',
              'Локальная форма тоже будет синхронизирована с пустым состоянием.',
            ],
            okText: 'Сбросить',
            cancelText: 'Отменить',
            focus: 'cancel',
            danger: true,
            cancelMessage: 'Сброс брендинга отменён.',
            cancelKind: 'info',
          });
          if (!confirmReset) {
            writeStatus('Сброс брендинга отменён.', false);
            return;
          }

          let nextRes = null;
          if (branding && typeof branding.reset === 'function') {
            nextRes = await branding.reset();
            syncFormFromPrefs(branding.load());
          } else {
            nextRes = await resetOnRouter();
            const nextCfg = normalize((nextRes && nextRes.config) ? nextRes.config : {});
            saveCache(nextCfg);
            applyFallback(nextCfg);
            syncFormFromPrefs(nextCfg);
          }
          if (nextRes && nextRes.ok) {
            setStatus('Брендинг сброшен на роутере');
            toast('Брендинг: сброшено', 'success');
          } else {
            setStatus('Сброшено локально (ошибка сброса на роутере): ' + (nextRes && nextRes.error ? nextRes.error : 'error'), true);
            toast('Сброс частично удался: локальное состояние обновлено, но ответ от роутера не подтвердился', 'warning');
          }
          return;

          const ok = window.confirm('Сбросить брендинг на роутере (глобально)?');
          if (!ok) return;
          let res = null;
          if (branding && typeof branding.reset === 'function') {
            res = await branding.reset();
            syncFormFromPrefs(branding.load());
          } else {
            res = await resetOnRouter();
            const cfg = normalize((res && res.config) ? res.config : {});
            saveCache(cfg);
            applyFallback(cfg);
            syncFormFromPrefs(cfg);
          }
          if (res && res.ok) {
            setStatus('Брендинг сброшен на роутере');
            toast('Брендинг: сброшено');
          } else {
            setStatus('Сброшено локально (ошибка сброса на роутере): ' + (res && res.error ? res.error : 'error'), true);
            toast('Сброшено локально (ошибка)', true);
          }
        } catch (e) {
          setStatus('Reset failed: ' + (e && e.message ? e.message : String(e)), true);
          toast('Reset failed', true);
        }
      });
    }

    // Enter-to-save for title
    if (titleEl) {
      titleEl.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && saveBtn) {
          e.preventDefault();
          saveBtn.click();
        }
      });
    }

    try {
      document.addEventListener('xkeen-ui-prefs-applied', () => {
        syncFromSource();
      });
    } catch (e) {}
  }

  Feature.init = function init() {
    if (!byId('dt-branding-card')) return;
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', () => { wire(); });
    } else {
      wire();
    }
  };

  try { Feature.init(); } catch (e) {}
})();
export function getBrandingPrefsApi() {
  try {
    return brandingPrefsModuleApi;
  } catch (error) {
    return null;
  }
}

export function initBrandingPrefs(...args) {
  const api = getBrandingPrefsApi();
  if (!api || typeof api.init !== 'function') return null;
  return api.init(...args);
}

export const brandingPrefsApi = Object.freeze({
  get: getBrandingPrefsApi,
  init: initBrandingPrefs,
});
