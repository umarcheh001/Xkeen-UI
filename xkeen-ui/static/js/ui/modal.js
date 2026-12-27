import { editorViewport, MOBILE_LAYOUT_QUERY, terminalOwnsViewport } from './responsive.js';
import { wireMobileEditorButtons } from './editor_toolbar_menu.js';
import { animateModalEnter, animateModalLayout, cancelAnimation } from '../pages/screen_motion.js';

(() => {
  'use strict';

  window.XKeen = window.XKeen || {};
  const XKeen = window.XKeen;
  XKeen.ui = XKeen.ui || {};
  XKeen.ui.modal = XKeen.ui.modal || {};

  const Modal = XKeen.ui.modal;
  const mobileLayout = window.matchMedia(MOBILE_LAYOUT_QUERY);
  const _modalBindings = new Map();

  function noop() {}

  function getUiModalApi() {
    try {
      if (XKeen.core && XKeen.core.uiModal) return XKeen.core.uiModal;
    } catch (e) {}
    try {
      if (XKeen.uiModal) return XKeen.uiModal;
    } catch (e2) {}
    return null;
  }

  function resolveModal(modalElOrId) {
    if (!modalElOrId) return null;
    if (typeof modalElOrId === 'string') {
      try { return document.getElementById(String(modalElOrId)); } catch (e) {}
      return null;
    }
    return modalElOrId;
  }

  function resolveModalId(modalElOrId) {
    const modalEl = resolveModal(modalElOrId);
    try {
      if (modalEl && modalEl.id) return String(modalEl.id);
    } catch (e) {}
    if (typeof modalElOrId === 'string') return String(modalElOrId);
    return '';
  }

  function focusModal(modalEl) {
    if (!modalEl) return;

    const run = () => {
      try {
        let focusEl = null;
        const selector = modalEl.dataset && modalEl.dataset.modalFocus
          ? String(modalEl.dataset.modalFocus || '').trim()
          : '';

        if (selector) {
          try { focusEl = modalEl.querySelector(selector); } catch (e0) {}
        }

        if (!focusEl) {
          focusEl = modalEl.querySelector(
            '[autofocus], input:not([type="hidden"]):not([disabled]), ' +
            'button:not([disabled]), [href], select:not([disabled]), ' +
            'textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
          );
        }

        if (focusEl && typeof focusEl.focus === 'function') {
          try { focusEl.focus({ preventScroll: true }); } catch (e1) { focusEl.focus(); }
        }
      } catch (e2) {}
    };

    try { requestAnimationFrame(run); } catch (e3) { run(); }
  }

  function applyModalOpenState(modalEl, isOpen, options) {
    if (!modalEl) return false;
    const nextOpen = !!isOpen;
    const prevOpen = isVisibleModal(modalEl);

    try {
      modalEl.classList.toggle('hidden', !nextOpen);
    } catch (e) {
      return false;
    }

    if (nextOpen && (!options || options.focus !== false)) {
      focusModal(modalEl);
    }

    try { Modal.syncBodyScrollLock(); } catch (e2) {}
    return prevOpen !== nextOpen;
  }

  function syncStoreModalState(modalElOrId, isOpen, meta) {
    const api = getUiModalApi();
    const modalId = resolveModalId(modalElOrId);
    if (!api || !modalId || typeof api.setOpen !== 'function') return false;
    try {
      api.setOpen(modalId, !!isOpen, meta);
      return true;
    } catch (e) {
      return false;
    }
  }

  function ensureStoreBinding(modalElOrId) {
    const modalEl = resolveModal(modalElOrId);
    const modalId = resolveModalId(modalEl);
    if (!modalEl || !modalId) return noop;

    // The state is kept per id, but screens switched without a reload bring a
    // new element under the same id (each screen has its own confirm dialog).
    // A binding left on the old element opened that one, out of sight, while
    // the dialog on display stayed hidden (45.1, 14.10.2026).
    const existing = _modalBindings.get(modalId);
    if (existing && existing.el === modalEl) return existing.unsubscribe;
    if (existing) {
      try { existing.unsubscribe(); } catch (e) {}
      _modalBindings.delete(modalId);
    }

    syncStoreModalState(modalEl, isVisibleModal(modalEl), { source: 'modal_dom_init' });

    const api = getUiModalApi();
    if (!api || typeof api.subscribeModal !== 'function') {
      _modalBindings.set(modalId, { el: modalEl, unsubscribe: noop });
      return noop;
    }

    const unsubscribe = api.subscribeModal(modalId, (isOpen) => {
      applyModalOpenState(modalEl, isOpen, { source: 'modal_store' });
    }, { immediate: true });

    _modalBindings.set(modalId, { el: modalEl, unsubscribe });
    return unsubscribe;
  }

  // ---------------------------------------------------------------------------
  // Body scroll lock (shared)
  // ---------------------------------------------------------------------------
  // Prevent background page scrolling when any modal/overlay is open.
  // Uses the existing CSS rule: body.modal-open { overflow: hidden; }
  Modal.syncBodyScrollLock = function syncBodyScrollLock() {
    try {
      const anyModal = !!document.querySelector('.modal:not(.hidden)');
      const fmFsOpen = (() => {
        try {
          const card = document.querySelector('.fm-card.is-fullscreen');
          if (!card || !card.isConnected) return false;
          const cs = window.getComputedStyle(card);
          if (!cs) return false;
          if (cs.display === 'none') return false;
          if (cs.visibility === 'hidden') return false;
          return true;
        } catch (e) {
          return false;
        }
      })();

      const xrayFsOpen = (() => {
        try {
          const card = document.querySelector('.log-card.is-fullscreen');
          if (!card || !card.isConnected) return false;
          const cs = window.getComputedStyle(card);
          if (!cs) return false;
          if (cs.display === 'none') return false;
          if (cs.visibility === 'hidden') return false;
          return true;
        } catch (e) {
          return false;
        }
      })();

      // NOTE: Terminal overlay (#terminal-overlay) is *not* treated as a modal for scroll-lock.
      // We intentionally keep the page scrollable while the terminal window is open.
      if (anyModal || fmFsOpen || xrayFsOpen) {
        document.body.classList.add('modal-open');
      } else {
        document.body.classList.remove('modal-open');
      }
    } catch (e) {
      // ignore
    }
  };

  // ---------------------------------------------------------------------------
  // Modal positioning + drag
  // ---------------------------------------------------------------------------
  const PAD = 8;
  // How far the pointer must travel before a header press counts as a drag.
  const DRAG_SLOP = 3;
  // Keep dragged/opened modals in a bounded stack. The global toast portal is
  // deliberately rendered just above Z_TOP_LIMIT so action results stay
  // readable while a modal remains open; confirmations still lead this stack.
  const Z_BASE = 90; // keep above .modal (60)
  const Z_CONFIRM_FLOOR = 130; // CSS fallback for #confirm-modal
  const Z_TOP_LIMIT = 2147483000; // leave room for tooltip/context-menu portals
  let _z = Z_BASE;
  
  // Persisted geometry (position + size)
  const STORAGE_PREFIX = 'xk.modal.state.v1.';
  const MIN_W = 260;
  const MIN_H = 160;

  function modalKey(modalEl) {
    if (!modalEl) return '';
    try {
      if (modalEl.dataset && modalEl.dataset.modalKey) return STORAGE_PREFIX + String(modalEl.dataset.modalKey);
    } catch (e) {}
    try {
      if (modalEl.id) return STORAGE_PREFIX + String(modalEl.id);
    } catch (e2) {}
    return '';
  }

  function canRemember(modalEl) {
    if (!modalEl || mobileLayout.matches) return false;
    try {
      if (modalEl.id === 'confirm-modal') return false;
      if (modalEl.classList && modalEl.classList.contains('modal-drawer')) return false;
      if (modalEl.dataset && modalEl.dataset.modalNopos === '1') return false;
      if (modalEl.dataset && modalEl.dataset.modalRemember === '0') return false;
    } catch (e) {}
    return !!modalKey(modalEl);
  }

  function canResize(modalEl) {
    if (!modalEl || mobileLayout.matches) return false;
    try {
      if (modalEl.id === 'confirm-modal') return false;
      if (modalEl.classList && modalEl.classList.contains('modal-drawer')) return false;
      if (modalEl.dataset && modalEl.dataset.modalNoresize === '1') return false;
    } catch (e) {}
    return true;
  }

  function loadState(modalEl) {
    if (!canRemember(modalEl)) return null;
    const key = modalKey(modalEl);
    if (!key) return null;

    let raw = null;
    try { raw = localStorage.getItem(key); } catch (e) {}
    if (!raw) return null;
    try {
      const obj = JSON.parse(raw);
      if (!obj || obj.v !== 1) return null;
      const x = Number(obj.x), y = Number(obj.y), w = Number(obj.w), h = Number(obj.h);
      if (![x, y, w, h].every((n) => Number.isFinite(n))) return null;
      return { v: 1, x, y, w, h };
    } catch (e2) {
      return null;
    }
  }

  function saveState(modalEl, contentEl) {
    if (!canRemember(modalEl) || !contentEl) return;
    let r = null;
    try { r = contentEl.getBoundingClientRect(); } catch (e) { r = null; }
    if (!r) return;

    const w = Math.max(MIN_W, r.width || MIN_W);
    const h = Math.max(MIN_H, r.height || MIN_H);
    const p = clampPos(r.left, r.top, w, h, PAD);

    const key = modalKey(modalEl);
    if (!key) return;
    const payload = { v: 1, x: Math.round(p.x), y: Math.round(p.y), w: Math.round(w), h: Math.round(h) };
    try { localStorage.setItem(key, JSON.stringify(payload)); } catch (e2) {}
  }

  function applyState(modalEl, contentEl, state) {
    if (!modalEl || !contentEl || !state) return false;
    if (!canRemember(modalEl)) return false;

    const viewMaxW = Math.max(200, window.innerWidth - PAD * 2);
    const viewMaxH = Math.max(150, window.innerHeight - PAD * 2);
    const positionOnly = !!(modalEl.dataset && modalEl.dataset.modalPositionOnly === '1');
    const w = Math.min(viewMaxW, Math.max(MIN_W, Number(state.w) || MIN_W));
    const h = Math.min(viewMaxH, Math.max(MIN_H, Number(state.h) || MIN_H));
    const p = clampPos(Number(state.x) || PAD, Number(state.y) || PAD, w, h, PAD);

    try {
      contentEl.style.position = 'fixed';
      contentEl.style.left = Math.round(p.x) + 'px';
      contentEl.style.top = Math.round(p.y) + 'px';
      // Content-sized dialogs may grow or shrink between openings. Restore
      // their location without pinning them to an obsolete saved size.
      contentEl.style.width = positionOnly ? '' : Math.round(w) + 'px';
      contentEl.style.height = positionOnly ? '' : Math.round(h) + 'px';
      contentEl.style.maxWidth = positionOnly ? '' : 'none';
      contentEl.style.maxHeight = positionOnly ? '' : 'none';
      contentEl.style.transform = 'none';
      contentEl.dataset.xkDragged = '1';
    } catch (e) {
      return false;
    }
    return true;
  }

  function refreshEmbeds(contentEl) {
    if (!contentEl) return;

    // CodeMirror refresh for editors in modals.
    try {
      contentEl.querySelectorAll('.CodeMirror').forEach((cmEl) => {
        try {
          const inst = cmEl && cmEl.CodeMirror;
          if (inst && typeof inst.refresh === 'function') inst.refresh();
        } catch (e2) {}
      });
    } catch (e) {}

    // Notify others.
    try {
      document.dispatchEvent(new CustomEvent('xkeen-modal-resize', { detail: { modal: modalElId(contentEl) } }));
    } catch (e3) {}
  }

  function modalElId(contentEl) {
    try {
      const m = contentEl.closest('.modal');
      if (m && m.id) return String(m.id);
    } catch (e) {}
    return '';
  }

  function ensureResizer(modalEl) {
    if (!modalEl) return;
    if (!canResize(modalEl)) return;
    const content = getContent(modalEl);
    if (!content) return;

    // Existing handle? Normalize it (helps when CSS is cached or partially overridden).
    try {
      const existing = content.querySelector('.modal-resizer');
      if (existing) {
        try { normalizeResizer(modalEl, existing); } catch (e0) {}
        return;
      }
    } catch (e) {}

    try {
      const h = document.createElement('div');
      h.className = 'modal-resizer';
      h.setAttribute('role', 'button');
      h.tabIndex = 0;
      content.appendChild(h);
      try { normalizeResizer(modalEl, h); } catch (e1) {}
    } catch (e2) {}
  }

  // Ensure the resize handle is always bottom-right and doesn't show an extra tooltip.
  function normalizeResizer(modalEl, handleEl) {
    if (!handleEl) return;

    // Always force a correct bottom-right geometry via inline styles
    // (protects against cached/old CSS that can leave the handle in normal flow).
    try {
      handleEl.style.position = 'absolute';
      const verticalOnly = modalEl?.dataset?.modalResizeVertical === '1';
      handleEl.style.right = verticalOnly ? 'auto' : '6px';
      handleEl.style.bottom = verticalOnly ? '3px' : '6px';
      handleEl.style.left = verticalOnly ? '50%' : 'auto';
      handleEl.style.top = 'auto';
      handleEl.style.zIndex = '50';
      handleEl.style.touchAction = 'none';
      handleEl.style.userSelect = 'none';
      handleEl.style.transform = verticalOnly ? 'translateX(-50%)' : '';
      handleEl.style.cursor = verticalOnly ? 'ns-resize' : '';
    } catch (e) {}

    // A resize affordance is not a semantic action and must never create a
    // hover tooltip.  The tooltip portal can otherwise outlive a modal when
    // the pointer remains stationary while the dialog closes or moves.
    try { handleEl.removeAttribute('title'); } catch (e2) {}
    try { handleEl.removeAttribute('data-tooltip'); } catch (e3) {}
    try { handleEl.setAttribute('data-tooltip-silent', '1'); } catch (e4) {}
    try {
      if (!handleEl.getAttribute('aria-label')) handleEl.setAttribute('aria-label', modalEl?.dataset?.modalResizeVertical === '1' ? 'Изменить высоту' : 'Resize');
    } catch (e5) {}
  }

  function isVisibleModal(modalEl) {
    if (!modalEl) return false;
    try {
      if (!modalEl.isConnected) return false;
      if (modalEl.classList && modalEl.classList.contains('hidden')) return false;
      const cs = window.getComputedStyle ? window.getComputedStyle(modalEl) : null;
      if (cs && (cs.display === 'none' || cs.visibility === 'hidden')) return false;
      return true;
    } catch (e) {
      return false;
    }
  }

  function getContent(modalEl) {
    try { return modalEl ? modalEl.querySelector('.modal-content') : null; } catch (e) {}
    return null;
  }

  function clampPos(x, y, w, h, pad = PAD) {
    const maxX = Math.max(pad, window.innerWidth - w - pad);
    const maxY = Math.max(pad, window.innerHeight - h - pad);
    return {
      x: Math.min(Math.max(pad, x), maxX),
      y: Math.min(Math.max(pad, y), maxY),
    };
  }

  function resetContentPosition(contentEl) {
    if (!contentEl) return;
    // Only reset properties that we set for draggable/fixed positioning.
    try {
      contentEl.style.position = '';
      contentEl.style.left = '';
      contentEl.style.top = '';
      contentEl.style.width = '';
      contentEl.style.height = '';
      contentEl.style.transform = '';
      contentEl.style.maxWidth = '';
      contentEl.style.maxHeight = '';
    } catch (e) {}
    try { delete contentEl.dataset.xkDragged; } catch (e2) {}
  }

  function ensureContentInViewport(modalEl) {
    // Mobile dimensions belong to CSS; desktop clamping would pin a full-screen sheet.
    if (mobileLayout.matches) return;
    if (!isVisibleModal(modalEl)) return;
    if (modalEl.classList && modalEl.classList.contains('modal-drawer')) return;
    if (modalEl.dataset && modalEl.dataset.modalNopos === '1') return;

    const content = getContent(modalEl);
    if (!content) return;

    let r;
    try { r = content.getBoundingClientRect(); } catch (e) { r = null; }
    if (!r) return;

    // If it's already within bounds, do nothing.
    const outTop = r.top < PAD;
    const outLeft = r.left < PAD;
    const outRight = r.right > (window.innerWidth - PAD);
    const outBottom = r.bottom > (window.innerHeight - PAD);
    if (!(outTop || outLeft || outRight || outBottom)) return;

    // Freeze current geometry to fixed positioning, then clamp.
    const viewMaxW = Math.max(200, window.innerWidth - PAD * 2);
    const viewMaxH = Math.max(150, window.innerHeight - PAD * 2);
    const w = Math.min(viewMaxW, Math.max(200, r.width || 520));
    const h = Math.min(viewMaxH, Math.max(150, r.height || 320));
    const p = clampPos(r.left, r.top, w, h, PAD);

    try {
      content.style.position = 'fixed';
      content.style.left = Math.round(p.x) + 'px';
      content.style.top = Math.round(p.y) + 'px';
      content.style.width = Math.round(w) + 'px';
      content.style.height = Math.round(h) + 'px';
      content.style.maxWidth = 'none';
      content.style.maxHeight = 'none';
      content.style.transform = 'none';
      content.dataset.xkDragged = '1';
    } catch (e2) {}
  }

  function bringModalToFront(modalEl) {
    if (!modalEl) return;
    const isConfirm = (modalEl.id === 'confirm-modal');
    try {
      const floor = isConfirm
        ? Math.max(Z_BASE + 40, Z_CONFIRM_FLOOR, visibleModalZCeiling(modalEl, { includeConfirm: true }) + 1)
        : Math.max(Z_BASE, visibleModalZCeiling(modalEl, { includeConfirm: false }) + 1);
      _z = clampModalZ(Math.max(_z + 1, floor));
      modalEl.style.zIndex = String(_z);
    } catch (e) {}
  }

  function onModalOpen(modalEl) {
    modalEl.inert = false;
    modalEl.removeAttribute('aria-hidden');
    const content = getContent(modalEl);
    if (!content) return;

    // Restore user geometry if saved.
    let applied = false;
    try {
      const st = loadState(modalEl);
      if (st) applied = applyState(modalEl, content, st);
    } catch (e0) {}

    // If nothing saved, reset any previous dragged/resized position so default flex centering works.
    // (Also fixes cases where a modal got stuck off-screen.)
    if (!applied) {
      if (!(modalEl.classList && modalEl.classList.contains('modal-drawer'))) {
        resetContentPosition(content);
      }
    }

    // Add resize handle (if enabled for this modal).
    try { ensureResizer(modalEl); } catch (e1) {}

    bringModalToFront(modalEl);

    // After layout, ensure it's on-screen (best effort).
    try {
      requestAnimationFrame(() => {
        if (!isVisibleModal(modalEl)) return;
        ensureContentInViewport(modalEl);
        if (applied) refreshEmbeds(content);
        if (!(mobileLayout.matches && usesMobileSheet(modalEl))) animateModalEnter(content);
      });
    } catch (e) {
      try { ensureContentInViewport(modalEl); } catch (e2) {}
      if (applied) { try { refreshEmbeds(content); } catch (e3) {} }
    }

    // Keep body scroll lock correct.
    try { Modal.syncBodyScrollLock(); } catch (e3) {}
  }

  function onModalClose(modalEl) {
    if (modalEl.hasAttribute('data-modal-expanded')) Modal.setExpanded(modalEl, false);
    cancelAnimation(getContent(modalEl));
    // The exit transition stays visible briefly, while the dialog is already closed.
    modalEl.inert = true;
    modalEl.setAttribute('aria-hidden', 'true');
    try { Modal.syncBodyScrollLock(); } catch (e) {}
  }

  function readModalBool(modalEl, keys, fallback) {
    if (!modalEl || !modalEl.dataset || !Array.isArray(keys)) return fallback;
    for (let i = 0; i < keys.length; i += 1) {
      const key = keys[i];
      const raw = String(modalEl.dataset[key] || '').trim().toLowerCase();
      if (!raw) continue;
      if (raw === '0' || raw === 'false' || raw === 'no' || raw === 'off') return false;
      if (raw === '1' || raw === 'true' || raw === 'yes' || raw === 'on') return true;
    }
    return fallback;
  }

  function canCloseOnBackdrop(modalEl) {
    return readModalBool(modalEl, ['modalBackdropClose', 'modalCloseBackdrop'], true);
  }

  function canCloseOnEscape(modalEl) {
    return readModalBool(modalEl, ['modalEscClose', 'modalCloseEsc'], true);
  }

  function usesMobileSheet(modalEl) {
    return document.body.classList.contains('panel-page')
      && modalEl.matches('[data-operator-modal-family]:not(.modal-drawer)')
      && CSS.supports('transition-behavior: allow-discrete');
  }

  function findCloseControl(modalEl) {
    if (!modalEl || !modalEl.querySelector) return null;
    try {
      return modalEl.querySelector(
        '.modal-header .modal-close:not([disabled]), ' +
        '.modal-close:not([disabled]), ' +
        '[data-modal-close]:not([disabled]), ' +
        'button[id$="-close-btn"]:not([disabled])'
      );
    } catch (e) {
      return null;
    }
  }

  function modalZIndex(modalEl) {
    if (!modalEl) return 0;
    let inlineZ = null;
    let computedZ = null;
    try {
      const inline = Number.parseInt(String(modalEl.style && modalEl.style.zIndex ? modalEl.style.zIndex : ''), 10);
      if (Number.isFinite(inline)) inlineZ = inline;
    } catch (e) {}
    try {
      const cs = window.getComputedStyle ? window.getComputedStyle(modalEl) : null;
      const value = Number.parseInt(String(cs && cs.zIndex ? cs.zIndex : ''), 10);
      if (Number.isFinite(value)) computedZ = value;
    } catch (e2) {}
    if (inlineZ != null && computedZ != null) return Math.max(inlineZ, computedZ);
    if (inlineZ != null) return inlineZ;
    if (computedZ != null) return computedZ;
    return 0;
  }

  function clampModalZ(value) {
    const z = Number(value);
    if (!Number.isFinite(z)) return Z_BASE;
    return Math.min(Z_TOP_LIMIT, Math.max(Z_BASE, Math.floor(z)));
  }

  function visibleModalZCeiling(exceptModalEl, options) {
    const includeConfirm = !!(options && options.includeConfirm);
    let ceiling = Z_BASE;
    try {
      const modals = document.querySelectorAll('.modal');
      modals.forEach((modalEl) => {
        if (!modalEl || modalEl === exceptModalEl) return;
        if (!includeConfirm && modalEl.id === 'confirm-modal') return;
        if (!isVisibleModal(modalEl)) return;
        ceiling = Math.max(ceiling, clampModalZ(modalZIndex(modalEl)));
      });
    } catch (e) {}
    return ceiling;
  }

  function getTopmostVisibleModal() {
    let best = null;
    let bestZ = -Infinity;
    let bestIdx = -1;
    try {
      const modals = document.querySelectorAll('.modal');
      modals.forEach((modalEl, idx) => {
        if (!isVisibleModal(modalEl)) return;
        const z = modalZIndex(modalEl);
        if (!best || z > bestZ || (z === bestZ && idx > bestIdx)) {
          best = modalEl;
          bestZ = z;
          bestIdx = idx;
        }
      });
    } catch (e) {}
    return best;
  }

  function requestModalClose(modalElOrId, meta) {
    const modalEl = resolveModal(modalElOrId);
    if (!modalEl || !isVisibleModal(modalEl)) return false;

    const detail = {
      modal: modalEl,
      modalId: resolveModalId(modalEl),
      meta: meta && typeof meta === 'object' ? Object.assign({}, meta) : {},
    };

    try {
      const ev = new CustomEvent('xkeen:modal-request-close', {
        bubbles: true,
        cancelable: true,
        detail,
      });
      if (!modalEl.dispatchEvent(ev)) return false;
    } catch (e) {}

    const closeControl = findCloseControl(modalEl);
    if (closeControl && closeControl !== (detail.meta && detail.meta.triggerEl)) {
      try { closeControl.click(); } catch (e2) {}
      if (!isVisibleModal(modalEl)) return true;
      if (getTopmostVisibleModal() !== modalEl) return false;
    }

    return Modal.close(modalEl, Object.assign({ source: 'modal_request_close' }, detail.meta || {}));
  }

  function queueModalCloseRequest(modalElOrId, meta, shouldClose) {
    const modalEl = resolveModal(modalElOrId);
    if (!modalEl) return;
    try {
      setTimeout(() => {
        try {
          if (typeof shouldClose === 'function' && !shouldClose()) return;
          requestModalClose(modalEl, meta);
        } catch (e) {}
      }, 0);
    } catch (e2) {
      try {
        if (typeof shouldClose === 'function' && !shouldClose()) return;
        requestModalClose(modalEl, meta);
      } catch (e3) {}
    }
  }

  // ---------------- Drag handling (delegated) ----------------
  let drag = null;
  let resize = null;

  function isInteractiveTarget(t) {
    if (!t || !t.closest) return false;
    // Don't start dragging when interacting with controls.
    return !!t.closest('button, a, input, textarea, select, label, .cm-toolbar, .CodeMirror');
  }

  function startDrag(e, modalEl, contentEl, handleEl) {
    if (!contentEl) return;
    cancelAnimation(contentEl);
    let r;
    try { r = contentEl.getBoundingClientRect(); } catch (err) { r = null; }
    if (!r) return;

    const w = Math.max(200, r.width || 520);
    const h = Math.max(150, r.height || 320);

    bringModalToFront(modalEl);

    const clientX = (e && typeof e.clientX === 'number') ? e.clientX : 0;
    const clientY = (e && typeof e.clientY === 'number') ? e.clientY : 0;

    // Geometry is frozen on the first real movement, not here: a plain click on
    // the header used to pin the dialog to fixed coordinates and drop its
    // max-height, so a dialog that sizes itself to the viewport suddenly grew
    // to its full content height and had to be dragged back into place.
    drag = {
      modal: modalEl,
      content: contentEl,
      handle: handleEl || null,
      pointerId: (e && typeof e.pointerId === 'number') ? e.pointerId : null,
      offX: clientX - r.left,
      offY: clientY - r.top,
      startX: clientX,
      startY: clientY,
      moved: false,
      w,
      h,
      baseX: Math.round(r.left),
      baseY: Math.round(r.top),
      targetX: Math.round(r.left),
      targetY: Math.round(r.top),
      raf: 0,
    };

    // Capture pointer on the actual handle element to keep drag smooth even over iframes.
    try {
      const cap = drag.handle || contentEl;
      if (cap && cap.setPointerCapture && drag.pointerId != null) {
        cap.setPointerCapture(drag.pointerId);
      }
    } catch (err4) {}

    try { e.preventDefault(); } catch (err5) {}
  }

  function beginDragGeometry(state) {
    if (!state || state.moved || !state.content) return;
    state.moved = true;
    const contentEl = state.content;

    // Freeze current position into fixed coordinates.
    try {
      contentEl.style.position = 'fixed';
      contentEl.style.left = state.baseX + 'px';
      contentEl.style.top = state.baseY + 'px';
      contentEl.style.width = Math.round(state.w) + 'px';
      contentEl.style.height = Math.round(state.h) + 'px';
      contentEl.style.maxWidth = 'none';
      contentEl.style.maxHeight = 'none';
      // Keep the physical geometry stable and move it with a compositor
      // transform below. Updating `left`/`top` on every pointer event makes
      // large master/detail modals (notably the DAT index) repaint their
      // entire scrollable content and feels jerky on lower-powered devices.
      contentEl.style.transform = 'translate3d(0, 0, 0)';
      contentEl.dataset.xkDragged = '1';
    } catch (err2) {}

    try {
      state.modal.classList.add('is-dragging');
      contentEl.style.willChange = 'transform';
    } catch (err2a) {}

    try {
      document.documentElement.style.userSelect = 'none';
      document.documentElement.style.cursor = 'move';
    } catch (err3) {}
  }

  function moveDrag(e) {
    if (!drag || !drag.content) return;
    const clientX = (e && typeof e.clientX === 'number') ? e.clientX : 0;
    const clientY = (e && typeof e.clientY === 'number') ? e.clientY : 0;
    if (!drag.moved) {
      // A few pixels of slip while clicking must not count as a drag.
      const slipped = Math.abs(clientX - drag.startX) > DRAG_SLOP
        || Math.abs(clientY - drag.startY) > DRAG_SLOP;
      if (!slipped) return;
      beginDragGeometry(drag);
    }
    const p = clampPos(clientX - drag.offX, clientY - drag.offY, drag.w, drag.h, PAD);
    drag.targetX = Math.round(p.x);
    drag.targetY = Math.round(p.y);

    // Pointer events may arrive more often than paint. Coalesce them into one
    // GPU-friendly transform per frame instead of repeatedly forcing layout
    // through `left`/`top`.
    if (drag.raf) return;
    try {
      drag.raf = requestAnimationFrame(() => {
        if (!drag || !drag.content) return;
        drag.raf = 0;
        const dx = drag.targetX - drag.baseX;
        const dy = drag.targetY - drag.baseY;
        drag.content.style.transform = `translate3d(${dx}px, ${dy}px, 0)`;
      });
    } catch (err) {}
  }

  function endDrag() {
    if (!drag) return;

    const activeDrag = drag;
    if (!activeDrag.moved) {
      // Nothing was dragged, so nothing about the dialog's geometry changed.
      try {
        const cap = activeDrag.handle || activeDrag.content;
        if (cap && cap.releasePointerCapture && activeDrag.pointerId != null) {
          cap.releasePointerCapture(activeDrag.pointerId);
        }
      } catch (e4) {}
      drag = null;
      return;
    }
    try {
      if (activeDrag.raf) cancelAnimationFrame(activeDrag.raf);
      activeDrag.raf = 0;
      activeDrag.content.style.left = activeDrag.targetX + 'px';
      activeDrag.content.style.top = activeDrag.targetY + 'px';
      activeDrag.content.style.transform = 'none';
      activeDrag.content.style.willChange = '';
      activeDrag.modal.classList.remove('is-dragging');
    } catch (e0) {}

    try { saveState(activeDrag.modal, activeDrag.content); } catch (e1) {}
    try { refreshEmbeds(activeDrag.content); } catch (e2) {}

    try {
      document.documentElement.style.userSelect = '';
      document.documentElement.style.cursor = '';
    } catch (e) {}
    // Release pointer capture from the same element we captured on.
    try {
      const cap = drag.handle || drag.content;
      if (cap && cap.releasePointerCapture && drag.pointerId != null) {
        cap.releasePointerCapture(drag.pointerId);
      }
    } catch (e3) {}
    drag = null;
  }



  // ---------------- Resize handling (bottom-right handle) ----------------
  let _resizeRaf = 0;

  function scheduleRefresh(contentEl) {
    if (!contentEl) return;
    try {
      if (_resizeRaf) return;
      _resizeRaf = requestAnimationFrame(() => {
        _resizeRaf = 0;
        refreshEmbeds(contentEl);
      });
    } catch (e) {
      try { refreshEmbeds(contentEl); } catch (e2) {}
    }
  }

  function startResize(e, modalEl, contentEl, handleEl) {
    if (!contentEl) return;
    cancelAnimation(contentEl);
    let r;
    try { r = contentEl.getBoundingClientRect(); } catch (err) { r = null; }
    if (!r) return;

    const w = Math.max(MIN_W, r.width || MIN_W);
    const h = Math.max(MIN_H, r.height || MIN_H);

    try {
      contentEl.style.position = 'fixed';
      contentEl.style.left = Math.round(r.left) + 'px';
      contentEl.style.top = Math.round(r.top) + 'px';
      contentEl.style.width = Math.round(w) + 'px';
      contentEl.style.height = Math.round(h) + 'px';
      contentEl.style.maxWidth = 'none';
      contentEl.style.maxHeight = 'none';
      contentEl.style.transform = 'none';
      contentEl.dataset.xkDragged = '1';
    } catch (err2) {}

    bringModalToFront(modalEl);

    const clientX = (e && typeof e.clientX === 'number') ? e.clientX : 0;
    const clientY = (e && typeof e.clientY === 'number') ? e.clientY : 0;

    resize = {
      modal: modalEl,
      content: contentEl,
      handle: handleEl || null,
      pointerId: (e && typeof e.pointerId === 'number') ? e.pointerId : null,
      startX: clientX,
      startY: clientY,
      left: r.left,
      top: r.top,
      startW: w,
      startH: h,
    };

    try {
      document.documentElement.style.userSelect = 'none';
      document.documentElement.style.cursor = 'se-resize';
    } catch (err3) {}

    // Capture pointer on the actual handle element to keep resize smooth even over iframes.
    try {
      const cap = resize.handle || contentEl;
      if (cap && cap.setPointerCapture && resize.pointerId != null) {
        cap.setPointerCapture(resize.pointerId);
      }
    } catch (err4) {}

    try { e.preventDefault(); } catch (err5) {}
  }

  function moveResize(e) {
    if (!resize || !resize.content) return;

    const clientX = (e && typeof e.clientX === 'number') ? e.clientX : 0;
    const clientY = (e && typeof e.clientY === 'number') ? e.clientY : 0;

    const dx = clientX - resize.startX;
    const dy = clientY - resize.startY;

    const left = Number.parseFloat(resize.content.style.left) || resize.left || PAD;
    const top = Number.parseFloat(resize.content.style.top) || resize.top || PAD;

    const maxW = Math.max(MIN_W, window.innerWidth - left - PAD);
    const maxH = Math.max(MIN_H, window.innerHeight - top - PAD);

    const w = resize.modal?.dataset?.modalResizeVertical === '1'
      ? resize.startW
      : Math.max(MIN_W, Math.min(maxW, resize.startW + dx));
    const h = Math.max(MIN_H, Math.min(maxH, resize.startH + dy));

    try {
      resize.content.style.width = Math.round(w) + 'px';
      resize.content.style.height = Math.round(h) + 'px';
    } catch (err) {}

    scheduleRefresh(resize.content);
  }

  function endResize() {
    if (!resize) return;

    try { saveState(resize.modal, resize.content); } catch (e0) {}
    try { refreshEmbeds(resize.content); } catch (e1) {}

    try {
      document.documentElement.style.userSelect = '';
      document.documentElement.style.cursor = '';
    } catch (e) {}

    // Release pointer capture from the same element we captured on.
    try {
      const cap = resize.handle || resize.content;
      if (cap && cap.releasePointerCapture && resize.pointerId != null) {
        cap.releasePointerCapture(resize.pointerId);
      }
    } catch (e2) {}

    resize = null;
  }
  function bindDelegatedDrag() {
    // Use Pointer Events when available (works for mouse + touch).
    const downEv = (window.PointerEvent ? 'pointerdown' : 'mousedown');
    const moveEv = (window.PointerEvent ? 'pointermove' : 'mousemove');
    const upEv = (window.PointerEvent ? 'pointerup' : 'mouseup');
    const cancelEv = (window.PointerEvent ? 'pointercancel' : 'mouseleave');

    document.addEventListener(downEv, (e) => {
      if (mobileLayout.matches) return;
      // Left mouse button only (touch has button==0 too in pointer events).
      if (e && typeof e.button === 'number' && e.button !== 0) return;

      // Resize handle (bottom-right corner)
      const rz = e.target && e.target.closest ? e.target.closest('.modal-resizer') : null;
      if (rz) {
        const modalEl = rz.closest('.modal');
        if (!isVisibleModal(modalEl)) return;
        if (modalEl.classList && modalEl.classList.contains('modal-drawer')) return;
        if (modalEl.dataset && modalEl.dataset.modalNoresize === '1') return;

        const contentEl = getContent(modalEl);
        if (!contentEl) return;

        // Cancel any active drag.
        if (drag) endDrag();

        startResize(e, modalEl, contentEl, rz);
        return;
      }

      const header = e.target && e.target.closest ? e.target.closest('.modal-header') : null;
      if (!header) return;
      if (isInteractiveTarget(e.target)) return;

      const modalEl = header.closest('.modal');
      if (!isVisibleModal(modalEl)) return;
      if (modalEl.hasAttribute('data-modal-expanded')) return;
      if (modalEl.classList && modalEl.classList.contains('modal-drawer')) return;
      if (modalEl.dataset && modalEl.dataset.modalNodrag === '1') return;

      const contentEl = getContent(modalEl);
      if (!contentEl) return;

      // Cancel any active resize.
      if (resize) endResize();

      startDrag(e, modalEl, contentEl, header);
    }, { passive: false, capture: true });

    document.addEventListener(moveEv, (e) => {
      if (resize) {
        moveResize(e);
        return;
      }
      if (drag) moveDrag(e);
    }, { passive: true });

    document.addEventListener(upEv, () => {
      if (resize) endResize();
      if (drag) endDrag();
    }, { passive: true });

    document.addEventListener(cancelEv, () => {
      if (resize) endResize();
      if (drag) endDrag();
    }, { passive: true });

    // Keep open modals inside viewport when window resizes.
    window.addEventListener('resize', () => {
      try {
        const open = document.querySelectorAll('.modal:not(.hidden)');
        open.forEach((m) => {
          if (m.hasAttribute('data-modal-expanded')) return;
          if (mobileLayout.matches) resetContentPosition(getContent(m));
          else ensureContentInViewport(m);
        });
      } catch (e) {}
    }, { passive: true });
  }

  function bindSheetDismiss() {
    const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
    let pull = null;

    function reset() {
      if (!pull) return;
      pull.modal.removeAttribute('data-xk-modal-pulling');
      pull.modal.style.removeProperty('--xk-modal-pull');
      pull = null;
    }

    document.addEventListener('pointerdown', (event) => {
      reset();
      if (event.pointerType !== 'touch' || !event.isPrimary || !mobileLayout.matches || reducedMotion.matches) return;
      const header = event.target.closest('.modal-header');
      const modal = header?.closest('.modal');
      if (!modal || !usesMobileSheet(modal) || !canCloseOnBackdrop(modal) || modal !== getTopmostVisibleModal()) return;
      if (event.target.closest('button, a, input, select, textarea, label, [role="button"], [contenteditable]')) return;
      const content = getContent(modal);
      if (!content || content.getAnimations().length) return;
      pull = { modal, id: event.pointerId, x: event.clientX, y: event.clientY, start: event.timeStamp, distance: 0 };
    }, { passive: true });

    document.addEventListener('pointermove', (event) => {
      if (pull?.id !== event.pointerId) return;
      if (!isVisibleModal(pull.modal)) { reset(); return; }
      const dx = Math.abs(event.clientX - pull.x);
      const dy = event.clientY - pull.y;
      if (!pull.distance) {
        if (Math.max(dx, Math.abs(dy)) < 10) return;
        if (dy < dx * 1.2 || dy <= 0) { reset(); return; }
        pull.modal.setAttribute('data-xk-modal-pulling', '');
      }
      pull.distance = Math.max(0, dy);
      pull.modal.style.setProperty('--xk-modal-pull', `${pull.distance}px`);
    }, { passive: true });

    document.addEventListener('pointerup', (event) => {
      if (pull?.id !== event.pointerId) return;
      const { modal, distance, start } = pull;
      const fling = distance >= 48 && distance / Math.max(1, event.timeStamp - start) >= 0.6;
      if ((distance >= 88 || fling) && modal === getTopmostVisibleModal()) {
        requestModalClose(modal, { source: 'modal_sheet_swipe' });
      }
      reset();
    }, { passive: true });
    document.addEventListener('pointercancel', reset, { passive: true });
    window.addEventListener('resize', reset, { passive: true });
    mobileLayout.addEventListener('change', reset);
    reducedMotion.addEventListener('change', reset);
  }

  function bindDelegatedDismiss() {
    document.addEventListener('click', (e) => {
      const target = e && e.target;
      if (!target) return;

      const expand = target.closest?.('[data-modal-expand]');
      if (expand) {
        const modal = expand.closest('.modal, dialog');
        if (modal) Modal.setExpanded(modal, !modal.hasAttribute('data-modal-expanded'));
        return;
      }

      try {
        const closeBtn = target.closest ? target.closest('.modal-close, [data-modal-close]') : null;
        if (closeBtn) {
          const modalEl = closeBtn.closest ? closeBtn.closest('.modal') : null;
          if (!isVisibleModal(modalEl)) return;
          queueModalCloseRequest(modalEl, {
            source: 'modal_close_button_fallback',
            triggerEl: closeBtn,
          }, () => isVisibleModal(modalEl) && getTopmostVisibleModal() === modalEl);
          return;
        }
      } catch (e2) {}

      const modalEl = (target.classList && target.classList.contains('modal')) ? target : null;
      if (!modalEl || !isVisibleModal(modalEl)) return;
      if (!canCloseOnBackdrop(modalEl)) return;

      queueModalCloseRequest(modalEl, {
        source: 'modal_backdrop',
        triggerEl: target,
      }, () => isVisibleModal(modalEl) && getTopmostVisibleModal() === modalEl);
    }, false);

    document.addEventListener('keydown', (e) => {
      if (!e || (e.key !== 'Escape' && e.key !== 'Esc')) return;
      if (e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey) return;
      if (e.isComposing) return;
      if (CSS.supports('selector(select:open)') && document.querySelector('select:open')) return;

      const modalEl = getTopmostVisibleModal();
      if (!modalEl || !canCloseOnEscape(modalEl)) return;

      queueModalCloseRequest(modalEl, {
        source: 'modal_escape',
        triggerEl: e.target || null,
      }, () => {
        if (e.defaultPrevented) return false;
        return isVisibleModal(modalEl) && getTopmostVisibleModal() === modalEl;
      });
    }, false);
  }

  // ---------------- Open/close observer ----------------
  const _openState = new WeakMap();

  function checkModalState(modalEl) {
    if (!modalEl || !(modalEl.classList && modalEl.classList.contains('modal'))) return;
    const cur = isVisibleModal(modalEl);
    const prev = _openState.get(modalEl);
    if (prev === cur) return;
    _openState.set(modalEl, cur);
    try { syncStoreModalState(modalEl, cur, { source: 'modal_dom' }); } catch (e0) {}
    if (cur) onModalOpen(modalEl);
    else onModalClose(modalEl);
  }

  function observeModals() {
    // Prime existing modals.
    try {
      document.querySelectorAll('.modal').forEach((m) => {
        _openState.set(m, isVisibleModal(m));
        try { syncStoreModalState(m, isVisibleModal(m), { source: 'modal_dom_init' }); } catch (e0) {}
        if (isVisibleModal(m)) onModalOpen(m);
      });
    } catch (e) {}

    if (typeof MutationObserver === 'undefined') return;
    try {
      const mo = new MutationObserver((mutations) => {
        for (const mu of mutations) {
          if (!mu) continue;
          if (mu.type === 'attributes' && mu.target) {
            if (mu.target.classList && mu.target.classList.contains('modal')) {
              checkModalState(mu.target);
            }
          }
          if (mu.type === 'childList') {
            try {
              (mu.addedNodes || []).forEach((n) => {
                if (!n || !n.querySelectorAll) return;
                if (n.classList && n.classList.contains('modal')) checkModalState(n);
                n.querySelectorAll('.modal').forEach((m) => checkModalState(m));
              });
            } catch (e2) {}
          }
        }
      });
      mo.observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ['class', 'style'] });
    } catch (e3) {}
  }

  // Public helpers (optional)
  Modal.ensureInViewport = function (modalEl) { try { ensureContentInViewport(modalEl); } catch (e) {} };
  Modal.resetPosition = function (modalEl) { try { resetContentPosition(getContent(modalEl)); } catch (e) {} };
  // A compact form can expand into a workbench without opening a second
  // dialog. Keep geometry restoration/clamping owned by the modal manager.
  Modal.refreshGeometry = function (modalElOrId, previousBounds) {
    const modalEl = resolveModal(modalElOrId);
    const content = getContent(modalEl);
    if (!modalEl || !content) return;
    cancelAnimation(content);
    resetContentPosition(content);
    const state = loadState(modalEl);
    if (state) applyState(modalEl, content, state);
    ensureResizer(modalEl);
    if (isVisibleModal(modalEl)) {
      ensureContentInViewport(modalEl);
      if (previousBounds) animateModalLayout(content, previousBounds);
    }
    refreshEmbeds(content);
  };
  Modal.bindState = function (modalElOrId) {
    try { return ensureStoreBinding(modalElOrId); } catch (e) {}
    return noop;
  };
  Modal.isOpen = function (modalElOrId) {
    const modalEl = resolveModal(modalElOrId);
    if (modalEl) return isVisibleModal(modalEl);
    try {
      const api = getUiModalApi();
      const modalId = resolveModalId(modalElOrId);
      if (api && modalId && typeof api.isOpen === 'function') return !!api.isOpen(modalId);
    } catch (e) {}
    return false;
  };
  Modal.focus = function (modalElOrId) {
    try { focusModal(resolveModal(modalElOrId)); } catch (e) {}
  };
  Modal.bringToFront = function (modalElOrId) {
    try { bringModalToFront(resolveModal(modalElOrId)); } catch (e) {}
  };
  Modal.open = function (modalElOrId, meta) {
    const modalEl = resolveModal(modalElOrId);
    const modalId = resolveModalId(modalEl);
    if (!modalEl || !modalId) return false;

    ensureStoreBinding(modalEl);

    const api = getUiModalApi();
    if (api && typeof api.open === 'function') {
      try {
        api.open(modalId, Object.assign({ source: 'modal_api' }, meta || {}));
        return true;
      } catch (e) {}
    }

    applyModalOpenState(modalEl, true, meta);
    try { syncStoreModalState(modalEl, true, { source: 'modal_api_fallback' }); } catch (e2) {}
    return true;
  };
  Modal.close = function (modalElOrId, meta) {
    const modalEl = resolveModal(modalElOrId);
    const modalId = resolveModalId(modalEl);
    if (!modalEl || !modalId) return false;

    ensureStoreBinding(modalEl);

    const api = getUiModalApi();
    if (api && typeof api.close === 'function') {
      try {
        api.close(modalId, Object.assign({ source: 'modal_api' }, meta || {}));
        return true;
      } catch (e) {}
    }

    applyModalOpenState(modalEl, false, meta);
    try { syncStoreModalState(modalEl, false, { source: 'modal_api_fallback' }); } catch (e2) {}
    return true;
  };
  Modal.toggle = function (modalElOrId, forceOpen, meta) {
    const nextOpen = (typeof forceOpen === 'boolean') ? forceOpen : !Modal.isOpen(modalElOrId);
    return nextOpen ? Modal.open(modalElOrId, meta) : Modal.close(modalElOrId, meta);
  };
  Modal.requestClose = function (modalElOrId, meta) {
    try { return requestModalClose(modalElOrId, meta); } catch (e) {}
    return false;
  };

  Modal.saveState = function (modalEl) { try { saveState(modalEl, getContent(modalEl)); } catch (e) {} };
  Modal.setExpanded = function (modal, expanded) {
    if (!modal || modal.hasAttribute('data-modal-expanded') === expanded) return;
    modal.toggleAttribute('data-modal-expanded', expanded);
    modal.querySelector('[data-modal-expand]')?.setAttribute('aria-pressed', String(expanded));
    requestAnimationFrame(() => refreshEmbeds(modal.matches('dialog') ? modal : getContent(modal)));
  };
  Modal.forgetState = function (modalElOrId) {
    try {
      const id = (typeof modalElOrId === 'string') ? modalElOrId : (modalElOrId && modalElOrId.id ? modalElOrId.id : '');
      if (!id) return;
      localStorage.removeItem(STORAGE_PREFIX + id);
    } catch (e) {}
  };

  // Init
  try {
    const syncViewport = () => {
      // Modules uses native dialog sizing. Browser chrome moving during a swipe
      // must not invalidate inherited editor variables across the whole list.
      if (document.body.classList.contains('modules-page') || terminalOwnsViewport()) return;
      const { top, height } = editorViewport();
      const root = document.documentElement;
      root.toggleAttribute('data-mobile-editor-keyboard', mobileLayout.matches && window.innerHeight - height > 80);
      if (!mobileLayout.matches) return;
      root.style.setProperty('--xk-editor-viewport-top', `${top}px`);
      root.style.setProperty('--xk-editor-viewport-height', `${height}px`);
    };
    window.visualViewport?.addEventListener('resize', syncViewport);
    window.visualViewport?.addEventListener('scroll', syncViewport);
    window.addEventListener('xkeen:top-level-route-change', syncViewport);
    window.addEventListener('xkeen:terminal-hidden', syncViewport);
    mobileLayout.addEventListener('change', syncViewport);
    syncViewport();
    bindDelegatedDrag();
    bindDelegatedDismiss();
    bindSheetDismiss();
    wireMobileEditorButtons(document);
    observeModals();
  } catch (e) {}
})();
