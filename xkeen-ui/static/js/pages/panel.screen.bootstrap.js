import './shell.shared.js';
import './panel_shell.shared.js';
import './panel.shared_compat.bundle.js';
import {
  applyPanelShellScrollSettings,
  getCurrentPanelShellView,
  showPanelShellView,
} from './panel_shell.shared.js';
import { applyPanelViewRuntime } from './panel.view_runtime.js';
import { ensurePanelModule } from './panel.module_loader.js';
import { bootPanelPage } from './panel.bootstrap_tail.bundle.js';
import { initPanelOperatorHeader } from './panel.mihomo_header.js';

let _panelFeatureBundlesPromise = null;
let _panelStartupReleased = false;

function waitForDocumentReady() {
  if (document.readyState !== 'loading') return Promise.resolve();
  return new Promise((resolve) => {
    document.addEventListener('DOMContentLoaded', resolve, { once: true });
  });
}

async function releasePanelStartupOverlay() {
  if (_panelStartupReleased) return Promise.resolve();
  _panelStartupReleased = true;

  try { window.clearTimeout(window.__xkPanelStartupFailOpen); } catch (error) {}
  // A new build may reload after refreshing cached assets; reveal only the final page.
  if (await window.XKeen?.buildRefresh?.done) return;
  const overlay = document.getElementById('global-xkeen-spinner');
  document.body?.classList.remove('xk-panel-startup');
  if (!overlay?.classList.contains('is-startup')) return;
  overlay.setAttribute('aria-busy', 'false');
  if (document.hidden || window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
    overlay.classList.remove('is-active', 'is-startup');
    return;
  }
  overlay.classList.add('is-leaving');
  return new Promise((resolve) => {
    const finish = (event) => {
      // The card and its expanding contents finish independently of the backdrop.
      if (event && (event.target !== overlay || event.propertyName !== 'opacity')) return;
      window.clearTimeout(timer);
      overlay.removeEventListener('transitionend', finish);
      overlay.classList.remove('is-active', 'is-startup', 'is-leaving');
      resolve();
    };
    const timer = window.setTimeout(finish, 320);
    overlay.addEventListener('transitionend', finish);
  });
}

export async function loadPanelFeatureBundles() {
  if (_panelFeatureBundlesPromise) return _panelFeatureBundlesPromise;

  _panelFeatureBundlesPromise = (async () => {
    const core = ensurePanelModule('panel-core', 'startup');
    const routing = ensurePanelModule('panel-routing', 'startup');
    const mihomo = ensurePanelModule('panel-mihomo', 'startup');
    const servers = ensurePanelModule('server-diagnostics-panel', 'startup');
    // Both engines continue loading. A slow or retrying background engine
    // must not hold up the restored workspace.
    const view = getCurrentPanelShellView();
    const engine = view === 'mihomo' ? mihomo : routing;
    await Promise.all([core, engine, servers]);

    return true;
  })();

  return _panelFeatureBundlesPromise;
}

function createPanelTopLevelApi() {
  return {
    activate() {
      initPanelOperatorHeader();
      applyPanelShellScrollSettings();
      try {
        const currentView = String(getCurrentPanelShellView() || '');
        if (currentView) {
          showPanelShellView(currentView);
          applyPanelViewRuntime(currentView);
        }
      } catch (error) {}
    },
    deactivate() {},
    serializeState() {
      try {
        return {
          currentView: String(getCurrentPanelShellView() || ''),
        };
      } catch (error) {
        return null;
      }
    },
    restoreState(state) {
      const nextView = state && typeof state === 'object' ? String(state.currentView || '') : '';
      if (!nextView) return false;
      try {
        showPanelShellView(nextView);
        return true;
      } catch (error) {
        return false;
      }
    },
  };
}

let _panelTopLevelApi = null;

export async function bootPanelScreen() {
  initPanelOperatorHeader();
  try {
    await waitForDocumentReady();
    // The view runtime shares in-flight imports with the startup loader. Start
    // the selected view without waiting for unrelated modules to finish.
    bootPanelPage();
    await loadPanelFeatureBundles();
  } finally {
    await releasePanelStartupOverlay();
  }
  window.requestAnimationFrame(() => { void ensurePanelModule('diagnostics-panel', 'after-paint'); });

  if (!_panelTopLevelApi) {
    _panelTopLevelApi = createPanelTopLevelApi();
  }

  return _panelTopLevelApi;
}

export function getPanelTopLevelApi() {
  if (_panelTopLevelApi) return _panelTopLevelApi;
  _panelTopLevelApi = createPanelTopLevelApi();
  return _panelTopLevelApi;
}
