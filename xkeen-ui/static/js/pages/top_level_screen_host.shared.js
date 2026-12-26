import { ensureXkeenRoot } from '../features/xkeen_runtime.js';
import { wireTopLevelNavigation } from './top_level_nav.shared.js';

const MOUNT_ID = 'xk-top-level-screen-mount';
const GLOBAL_BODY_NODE_IDS = new Set(['xk-tooltip-portal', 'xk-notification-popover']);

function ensureTopLevelRoot() {
  try {
    const xk = ensureXkeenRoot();
    if (!xk) return null;
    xk.topLevel = xk.topLevel && typeof xk.topLevel === 'object' ? xk.topLevel : {};
    return xk.topLevel;
  } catch (error) {
    return null;
  }
}

function ensureHostState() {
  try {
    const root = ensureTopLevelRoot();
    if (!root) return null;
    root.host = root.host && typeof root.host === 'object' ? root.host : {};
    root.host.styleKeys = root.host.styleKeys instanceof Set ? root.host.styleKeys : new Set();
    return root.host;
  } catch (error) {
    return null;
  }
}

function getDocumentRef() {
  try {
    return document || null;
  } catch (error) {
    return null;
  }
}

function getWindowRef() {
  try {
    return window || null;
  } catch (error) {
    return null;
  }
}

function getBodyRef() {
  const doc = getDocumentRef();
  return doc ? doc.body || null : null;
}

function cloneJson(value) {
  if (value == null) return null;
  try {
    return JSON.parse(JSON.stringify(value));
  } catch (error) {
    return value;
  }
}

function buildPageConfigRegexSource() {
  return /var\s+pageConfig\s*=\s*(\{[\s\S]*?\});\s*window\.XKeen\.pageConfig\s*=\s*pageConfig\s*;/;
}

function extractPageConfigFromDocument(doc) {
  if (!doc) return null;

  const scripts = Array.from(doc.querySelectorAll('script'));
  for (const script of scripts) {
    const text = String(script.textContent || '');
    if (!text.includes('window.XKeen.pageConfig')) continue;
    const match = text.match(buildPageConfigRegexSource());
    if (!match || !match[1]) continue;
    try {
      return JSON.parse(match[1]);
    } catch (error) {}
  }

  return null;
}

function buildStyleKey(node) {
  if (!node || typeof node !== 'object') return '';
  const tagName = String(node.tagName || '').toLowerCase();
  if (tagName === 'link') {
    try {
      const href = String(node.getAttribute('href') || '').trim();
      if (href) return `link:${href}`;
    } catch (error) {}
  }
  if (tagName === 'style') {
    const text = String(node.textContent || '').trim();
    if (text) return `style:${text}`;
  }
  return '';
}

function createScreenRoot(name) {
  const doc = getDocumentRef();
  if (!doc) return null;

  const root = doc.createElement('div');
  root.dataset.xkTopLevelScreenRoot = String(name || '');
  root.hidden = true;
  return root;
}

function shouldKeepBodyNodeGlobal(node) {
  if (!node || node.nodeType !== 1) return false;
  try {
    const id = String(node.id || '').trim();
    return !!(id && GLOBAL_BODY_NODE_IDS.has(id));
  } catch (error) {
    return false;
  }
}

export function ensureTopLevelScreenMount() {
  const doc = getDocumentRef();
  const body = getBodyRef();
  if (!doc || !body) return null;

  let mount = doc.getElementById(MOUNT_ID);
  if (mount) return mount;

  mount = doc.createElement('div');
  mount.id = MOUNT_ID;
  mount.dataset.xkTopLevelScreenMount = '1';

  const firstScript = Array.from(body.children).find((node) => String(node.tagName || '').toLowerCase() === 'script');
  if (firstScript && firstScript.parentNode === body) {
    body.insertBefore(mount, firstScript);
  } else {
    body.appendChild(mount);
  }

  return mount;
}

export function captureCurrentDocumentScreenSnapshot(name) {
  const doc = getDocumentRef();
  const body = getBodyRef();
  const mount = ensureTopLevelScreenMount();
  if (!doc || !body || !mount) return null;

  const root = createScreenRoot(name);
  if (!root) return null;

  const movableNodes = Array.from(body.childNodes).filter((node) => {
    if (!node) return false;
    if (node === mount) return false;
    if (shouldKeepBodyNodeGlobal(node)) return false;
    if (node.nodeType === 1 && String(node.tagName || '').toLowerCase() === 'script') return false;
    return true;
  });

  // Перенос узла — это удаление и вставка, и фокус на нём браузер снимает
  // молча. Пользователь, успевший нажать Tab до монтирования экрана,
  // оказывался ни на чём, поэтому возвращаем фокус туда, где он был.
  const focused = (doc.activeElement && doc.activeElement !== body
    && doc.activeElement !== doc.documentElement) ? doc.activeElement : null;

  movableNodes.forEach((node) => {
    root.appendChild(node);
  });

  mount.appendChild(root);
  root.hidden = false;

  if (focused && focused.isConnected && typeof focused.focus === 'function') {
    // Без preventScroll возврат фокуса дёргал бы страницу к шапке.
    try { focused.focus({ preventScroll: true }); } catch (error) { /* фокус не критичен */ }
  }

  return {
    name: String(name || ''),
    root,
    pageConfig: cloneJson(getWindowRef()?.XKeen?.pageConfig || null),
    title: String(doc.title || ''),
    bodyClass: String(body.className || ''),
    styles: [],
    isCurrentDocument: true,
  };
}

function importFetchedBodyNodes(doc, name) {
  const currentDoc = getDocumentRef();
  if (!doc || !currentDoc) return null;

  const root = createScreenRoot(name);
  if (!root) return null;

  const sourceNodes = Array.from(doc.body ? doc.body.childNodes : []).filter((node) => {
    if (!node) return false;
    if (shouldKeepBodyNodeGlobal(node)) return false;
    if (node.nodeType === 1 && String(node.tagName || '').toLowerCase() === 'script') return false;
    return true;
  });

  sourceNodes.forEach((node) => {
    root.appendChild(currentDoc.importNode(node, true));
  });

  return root;
}

function collectFetchedStyles(doc) {
  const currentDoc = getDocumentRef();
  if (!doc || !currentDoc) return [];

  const nodes = Array.from(doc.head ? doc.head.querySelectorAll('link[rel="stylesheet"], style') : []);
  return nodes.map((node) => {
    const clone = currentDoc.importNode(node, true);
    const key = buildStyleKey(clone);
    if (key) clone.dataset.xkTopLevelStyleKey = key;
    return clone;
  });
}

export async function fetchTopLevelScreenSnapshot(name, route) {
  const response = await fetch(String(route || ''), {
    method: 'GET',
    credentials: 'same-origin',
      cache: 'no-store',
    headers: {
      'X-Requested-With': 'XKeenTopLevelScreen',
    },
  });
  if (!response.ok) {
    throw new Error(`screen fetch failed: ${response.status}`);
  }

  const html = await response.text();
  const parser = new DOMParser();
  const doc = parser.parseFromString(html, 'text/html');

  return {
    name: String(name || ''),
    root: importFetchedBodyNodes(doc, name),
    pageConfig: extractPageConfigFromDocument(doc),
    title: String(doc.title || ''),
    bodyClass: String((doc.body && doc.body.className) || ''),
    styles: collectFetchedStyles(doc),
    isCurrentDocument: false,
  };
}

export async function ensureScreenStyles(snapshot) {
  const hostState = ensureHostState();
  const doc = getDocumentRef();
  if (!hostState || !doc || !snapshot || !Array.isArray(snapshot.styles)) return;

  // The first screen is rendered by the server, so its stylesheets already
  // live in <head> before the SPA host is created. Seed the registry from the
  // real document before importing another screen. Otherwise shared assets
  // such as styles.css are appended a second time after page-specific CSS and
  // silently win the cascade when the user navigates back.
  Array.from(doc.head ? doc.head.querySelectorAll('link[rel="stylesheet"], style') : []).forEach((node) => {
    const key = buildStyleKey(node);
    if (key) hostState.styleKeys.add(key);
  });

  const pending = [];
  snapshot.styles.forEach((node) => {
    if (!node) return;
    const moduleCssKey = node.getAttribute?.('data-xk-module-css');
    const existing = moduleCssKey && Array.from(doc.head.querySelectorAll('link[data-xk-module-css]'))
      .find((link) => link.getAttribute('data-xk-module-css') === moduleCssKey);
    // A module may have started loading in the panel just before navigation.
    // Reuse its link, but do not treat its presence as a completed download.
    if (existing) node = existing;
    const key = buildStyleKey(node);
    if (!existing && key && hostState.styleKeys.has(key)) return;
    if (key) hostState.styleKeys.add(key);
    // The module's overrides belong after the shared Operator styles.
    doc.head.appendChild(node);
    if (node.tagName === 'LINK' && !node.sheet) {
      // Mount runs before the outgoing screen leaves. Fetch all styles in
      // parallel and let the router recover a failed navigation on error.
      pending.push(new Promise((resolve, reject) => {
        const fail = () => {
          clearTimeout(timeout);
          hostState.styleKeys.delete(key);
          node.remove();
          reject(new Error(`Failed to load screen stylesheet: ${node.href}`));
        };
        const timeout = setTimeout(fail, 15000);
        node.addEventListener('load', () => {
          clearTimeout(timeout);
          resolve();
        }, { once: true });
        node.addEventListener('error', fail, { once: true });
      }));
    }
  });
  await Promise.all(pending);
}

export function applyScreenDocumentState(snapshot) {
  const doc = getDocumentRef();
  const body = getBodyRef();
  const win = getWindowRef();
  if (!doc || !body || !snapshot) return false;

  if (snapshot.title) doc.title = snapshot.title;
  body.className = String(snapshot.bodyClass || '');

  try {
    win.XKeen = win.XKeen || {};
    win.XKeen.pageConfig = cloneJson(snapshot.pageConfig || null);
  } catch (error) {}

  return true;
}

export function attachScreenRoot(snapshot) {
  const mount = ensureTopLevelScreenMount();
  const root = snapshot && snapshot.root ? snapshot.root : null;
  if (!mount || !root) return false;
  if (root.parentNode !== mount) {
    mount.appendChild(root);
  }
  root.hidden = false;
  // The markup of a screen is shown before its scripts arrive, and on a router
  // that takes seconds. Its navigation links must work from the first moment:
  // an unwired "Back" is a plain link and reloads the whole panel from scratch.
  try { wireTopLevelNavigation(root); } catch (error) {}
  return true;
}

// A screen shows its markup at once and starts its scripts after that. The
// router runs transitions one after another, so a screen that made it wait
// for those scripts also made the user wait to leave: "Back" did nothing
// until scripts nobody needed any more had finished loading. The start of a
// screen therefore runs beside the router, and this keeps track of whether
// the visit it belongs to is still the current one.
export function createScreenActivationTracker() {
  let visit = 0;
  let active = false;
  let pending = null;

  return {
    // Runs `work(isCurrent)` without making the caller wait for it.
    start(work, onFailure) {
      visit += 1;
      active = true;
      const ticket = visit;
      const isCurrent = () => active && ticket === visit;
      const run = Promise.resolve()
        .then(() => work(isCurrent))
        .catch((error) => {
          if (isCurrent() && typeof onFailure === 'function') onFailure(error);
        })
        .then(() => {
          if (pending === run) pending = null;
        });
      pending = run;
      return run;
    },
    // The screen is being left; true when its start has not finished yet.
    leave() {
      const unfinished = !!pending;
      active = false;
      visit += 1;
      return unfinished;
    },
    isActive() {
      return active;
    },
  };
}

// What the router did when a screen failed to start while it still waited
// for it: load the page the ordinary way.
export function recoverScreenActivationFailure(context, error) {
  try { console.error('[XKeen] top-level screen failed to start', error); } catch (secondaryError) {}
  try {
    const router = context && context.router;
    if (router && typeof router.hardNavigate === 'function' && context.route) {
      router.hardNavigate(context.route, true);
    }
  } catch (secondaryError) {}
}

export function detachScreenRoot(snapshot) {
  const mount = ensureTopLevelScreenMount();
  const root = snapshot && snapshot.root ? snapshot.root : null;
  if (!mount || !root) return false;
  root.hidden = true;
  if (root.parentNode === mount) {
    mount.removeChild(root);
  }
  return true;
}
