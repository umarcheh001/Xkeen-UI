// Auto-migrate legacy browser tooltips (title="...") to themed tooltips (data-tooltip="...").
// + Portal tooltip renderer (fixed-position) to avoid clipping inside overflow/rounded containers.
//
// Motivation: native browser tooltips (title) look чужеродно в тёмной теме
// и не совпадают со стилем подсказок на карточке «Роутинг Xray».
//
// This helper guarantees a consistent tooltip style across the whole UI.
//
// Rules:
//  - If an element has `title` and no `data-tooltip`, we copy title -> data-tooltip and remove title.
//  - If `data-tooltip` already exists, we just remove title to avoid double tooltips.
//  - We skip only <option> (inconsistent across browsers).
//  - Works for dynamic DOM updates (MutationObserver).

(function () {
  'use strict';

  const ATTR = 'data-tooltip';
  const PLACEMENT_ATTR = 'data-tooltip-placement';
  const MULTILINE_ATTR = 'data-tooltip-multiline';
  // We skip only <option> because it behaves inconsistently across browsers.
  // Inputs/selects/textarea are supported by the portal tooltip renderer.
  const SKIP_TAGS = new Set(['OPTION', 'SCRIPT', 'STYLE']);
  const LEGACY_ATTR = 'data-tip';

  // Portal tooltip (rendered in <body>) prevents tooltip clipping
  // when buttons are inside overflow:hidden/scroll containers.
  const PORTAL_ID = 'xk-tooltip-portal';
  const ENABLE_PORTAL_CLASS = 'xk-tooltip-portal';

  function canUsePortalTooltips() {
    try {
      // Respect touch devices where hover is not a primary interaction.
      // (Older browsers may not support matchMedia for these queries.)
      const mqHover = window.matchMedia ? window.matchMedia('(hover: hover)') : null;
      const mqFine = window.matchMedia ? window.matchMedia('(pointer: fine)') : null;
      if (mqHover && mqHover.matches === false) return false;
      if (mqFine && mqFine.matches === false) return false;
      return true;
    } catch (e) {
      return true;
    }
  }

  function normalizeText(s) {
    if (!s) return '';
    return String(s).replace(/\s+/g, ' ').trim();
  }

  function tooltipPlacementPreference(el) {
    if (!el || el.nodeType !== 1) return '';
    const value = normalizeText(el.getAttribute(PLACEMENT_ATTR)).toLowerCase();
    if (value === 'top' || value === 'bottom') return value;
    return '';
  }

  function isTooltipOwnerVisible(el) {
    if (!el || !el.isConnected) return false;
    if (el.tagName === 'DIALOG' && !el.open) return false;
    try {
      if (el.classList && el.classList.contains('hidden')) return false;
      const style = window.getComputedStyle ? window.getComputedStyle(el) : null;
      return !style || (style.display !== 'none' && style.visibility !== 'hidden');
    } catch (e) {
      return false;
    }
  }

  function isInteractiveEl(el) {
    if (!el || el.nodeType !== 1) return false;
    const tag = el.tagName;
    if (tag === 'BUTTON' || tag === 'A' || tag === 'INPUT' || tag === 'SELECT' || tag === 'TEXTAREA' || tag === 'SUMMARY') return true;
    const role = (el.getAttribute('role') || '').toLowerCase();
    if (role === 'button' || role === 'menuitem' || role === 'tab') return true;
    return false;
  }

  function findTooltipHost(el) {
    if (!el || el.nodeType !== 1) return null;
    if (isInteractiveEl(el)) return el;
    try {
      return el.closest ? el.closest('button,a,input,select,textarea,summary,[role="button"],[role="menuitem"],[role="tab"]') : null;
    } catch (e) {
      return null;
    }
  }

  function isIconOnlyControl(el) {
    if (!el || el.nodeType !== 1) return false;
    try {
      // Common icon-only classes in the UI
      if (el.classList && (el.classList.contains('btn-icon') || el.classList.contains('icon-btn') || el.classList.contains('terminal-tool-btn') || el.classList.contains('terminal-search-btn'))) {
        return true;
      }

      // Minimal visible text ("×", "…" etc.) is still an icon control.
      const text = normalizeText(el.textContent);
      if (!text || text.length <= 2) return true;

      // If it contains an SVG icon and only a very short text, treat it as icon-like.
      const hasSvg = !!(el.querySelector && el.querySelector('svg'));
      if (hasSvg && text.length <= 6) return true;

      return false;
    } catch (e) {
      return false;
    }
  }

  function migrateOne(el) {
    try {
      if (!el || el.nodeType !== 1) return; // Element
      if (SKIP_TAGS.has(el.tagName)) return;

      // Prefer title, but also migrate legacy data-tip (CodeMirror toolbar, etc.)
      const title = normalizeText(el.getAttribute('title'));
      const legacy = normalizeText(el.getAttribute(LEGACY_ATTR));
      const tip = title || legacy;
      if (!tip) return;

      if (!el.hasAttribute(ATTR)) el.setAttribute(ATTR, tip);

      // Remove native / legacy tooltip attributes to avoid double tooltips
      if (title) el.removeAttribute('title');
      if (legacy) el.removeAttribute(LEGACY_ATTR);
    } catch (e) {
      // silent: tooltips are non-critical
    }
  }

  // Optional helper: if an icon-only control has aria-label but no tooltip,
  // create a tooltip from aria-label.
  function maybeAddTooltipFromAriaLabel(el) {
    try {
      if (!el || el.nodeType !== 1) return;
      if (SKIP_TAGS.has(el.tagName)) return;
      const host = findTooltipHost(el);
      if (!host || SKIP_TAGS.has(host.tagName)) return;
      // Components that already communicate their state visually can opt out
      // of auto-generated aria-label tooltips without losing accessibility.
      if (host.hasAttribute('data-tooltip-silent')) return;

      // Do not override explicit tooltips.
      if (host.hasAttribute(ATTR) || host.hasAttribute('title') || host.hasAttribute(LEGACY_ATTR)) return;

      // Combobox triggers announce their purpose through the label and change
      // state with aria-expanded. A hover tooltip floats over the associated
      // listbox just as it opens, so it is visual noise rather than help.
      if (host.getAttribute('aria-haspopup') === 'listbox') return;

      // Form fields often use aria-label for accessibility/IME internals.
      // Turning those into hover tooltips creates noisy, misplaced portal tooltips
      // (for example xterm's helper textarea: "Terminal input").
      const hostTag = String(host.tagName || '').toUpperCase();
      if (hostTag === 'INPUT' || hostTag === 'TEXTAREA' || hostTag === 'SELECT') return;
      try {
        if (host.closest && host.closest('.xterm, .xterm-helpers, .xterm-helper-textarea')) return;
      } catch (e0) {}

      // Some libraries put aria-label on the child (SVG or span) instead of the button.
      const aria = normalizeText(el.getAttribute('aria-label')) || normalizeText(host.getAttribute('aria-label'));
      if (!aria) return;

      // Only for icon-like controls (avoid noisy tooltips on big buttons).
      if (!isIconOnlyControl(host)) return;

      host.setAttribute(ATTR, aria);
    } catch (e) {}
  }

  function migrateTree(root) {
    if (!root) return;

    // If root itself has title
    if (root.nodeType === 1 && root.hasAttribute && root.hasAttribute('title')) {
      migrateOne(root);
    }

    if (!root.querySelectorAll) return;

    const els = root.querySelectorAll('[title],[' + LEGACY_ATTR + ']');
    for (const el of els) migrateOne(el);

    // Auto tooltips for icon-only controls with aria-label
    const ariaEls = root.querySelectorAll('[aria-label]:not([' + ATTR + '])');
    for (const el of ariaEls) maybeAddTooltipFromAriaLabel(el);
  }

  function startObserver() {
    const target = document.body || document.documentElement;
    if (!target) return;

    const obs = new MutationObserver((mutations) => {
      for (const m of mutations) {
        if (m.type === 'attributes' && (m.attributeName === 'title' || m.attributeName === LEGACY_ATTR)) {
          migrateOne(m.target);
          continue;
        }
        if (m.type === 'attributes' && m.attributeName === 'aria-label') {
          maybeAddTooltipFromAriaLabel(m.target);
          continue;
        }

        if (m.type === 'childList') {
          for (const node of m.addedNodes) {
            if (node && node.nodeType === 1) migrateTree(node);
          }
        }
      }
    });

    obs.observe(target, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: ['title', LEGACY_ATTR, 'aria-label'],
    });
  }

  function ensurePortal() {
    if (!canUsePortalTooltips()) return null;
    if (document.getElementById(PORTAL_ID)) return document.getElementById(PORTAL_ID);

    // Mark the document so CSS can disable pseudo-element tooltips
    // and avoid double-rendering.
    try {
      document.documentElement.classList.add(ENABLE_PORTAL_CLASS);
    } catch (e) {}

    const portal = document.createElement('div');
    portal.id = PORTAL_ID;
    portal.setAttribute('hidden', '');
    portal.setAttribute('aria-hidden', 'true');
    portal.innerHTML =
      '<div class="xk-tooltip-bubble" role="tooltip">' +
      '  <div class="xk-tooltip-arrow"></div>' +
      '  <div class="xk-tooltip-text"></div>' +
      '</div>';

    try {
      document.body.appendChild(portal);
    } catch (e) {
      // body may not exist yet
      (document.documentElement || document).appendChild(portal);
    }

    return portal;
  }

  function startPortalTooltips() {
    let portal = null;
    let bubble = null;
    let arrow = null;
    let textEl = null;

    function ensurePortalRefs() {
      try {
        if (portal && bubble && arrow && textEl && document.documentElement.contains(portal)) {
          return true;
        }
      } catch (e) {}

      portal = ensurePortal();
      if (!portal) return false;

      bubble = portal.querySelector('.xk-tooltip-bubble');
      arrow = portal.querySelector('.xk-tooltip-arrow');
      textEl = portal.querySelector('.xk-tooltip-text');
      return !!(bubble && arrow && textEl);
    }

    if (!ensurePortalRefs()) return;

    let currentEl = null;
    let raf = 0;

    function hide() {
      if (!ensurePortalRefs()) return;
      if (raf) {
        cancelAnimationFrame(raf);
        raf = 0;
      }
      currentEl = null;
      portal.setAttribute('hidden', '');
      if (portal.parentElement !== document.body) document.body.appendChild(portal);
    }

    function positionFor(el) {
      if (!ensurePortalRefs()) {
        currentEl = null;
        return;
      }
      if (!el || !document.documentElement.contains(el)) {
        hide();
        return;
      }

      // Do not keep a bubble alive for an element that was hidden, detached
      // from an open modal, or explicitly opted out after the tooltip was
      // scheduled. This closes the small race where a modal is closed while
      // the pointer remains stationary over its former resize handle.
      try {
        if (!el.getClientRects().length || el.matches(':disabled, .modal-resizer, [data-tooltip-silent="1"], [data-xk-no-tooltip="1"]')) {
          hide();
          return;
        }
        const ownerModal = el.closest && el.closest('.modal, dialog');
        if (ownerModal && !isTooltipOwnerVisible(ownerModal)) {
          hide();
          return;
        }
        // Native modal dialogs are in the top layer, above the body portal.
        const container = el.closest('dialog[open]') || document.body;
        if (portal.parentElement !== container) container.appendChild(portal);
      } catch (e0) {
        hide();
        return;
      }

      // Многострочная подсказка (data-tooltip-multiline): каждая строка —
      // отдельный абзац, между абзацами пустая строка, чтобы заголовок и
      // пункты не сливались в один сплошной текст.
      const multiline = !!(el.hasAttribute && el.hasAttribute(MULTILINE_ATTR));
      const tip = multiline
        ? String(el.getAttribute(ATTR) || '').split('\n').map(normalizeText).filter(Boolean).join('\n\n')
        : normalizeText(el.getAttribute(ATTR));
      if (!tip) {
        hide();
        return;
      }

      // Fill text first, then measure bubble.
      bubble.classList.toggle('is-multiline', multiline);
      textEl.textContent = tip;
      portal.removeAttribute('hidden');
      portal.style.opacity = '0';

      // Force layout so getBoundingClientRect is correct.
      const rect = el.getBoundingClientRect();
      const bb = bubble.getBoundingClientRect();

      const vw = Math.max(1, window.innerWidth || document.documentElement.clientWidth || 1);
      const vh = Math.max(1, window.innerHeight || document.documentElement.clientHeight || 1);

      const margin = 10;
      const arrowGap = 10;

      // Prefer element-defined placement first, then fall back to "top".
      const fitsTop = rect.top >= (bb.height + arrowGap + margin);
      const fitsBottom = (vh - rect.bottom) >= (bb.height + arrowGap + margin);
      const preferredPos = tooltipPlacementPreference(el);
      let pos = 'top';
      if (preferredPos === 'bottom') {
        pos = fitsBottom ? 'bottom' : (fitsTop ? 'top' : 'bottom');
      } else if (preferredPos === 'top') {
        pos = fitsTop ? 'top' : (fitsBottom ? 'bottom' : 'top');
      } else {
        pos = fitsTop ? 'top' : (fitsBottom ? 'bottom' : 'top');
      }
      portal.dataset.pos = pos;

      const centerX = rect.left + rect.width / 2;
      let left = centerX - bb.width / 2;
      left = Math.max(margin, Math.min(left, vw - bb.width - margin));

      let top;
      if (pos === 'top') {
        top = rect.top - bb.height - arrowGap;
      } else {
        top = rect.bottom + arrowGap;
      }
      top = Math.max(margin, Math.min(top, vh - bb.height - margin));

      // Arrow should point to element center, but stay within bubble.
      const arrowSize = 12;
      let arrowLeft = centerX - left - arrowSize / 2;
      arrowLeft = Math.max(12, Math.min(arrowLeft, bb.width - arrowSize - 12));
      arrow.style.left = `${arrowLeft}px`;

      portal.style.transform = `translate3d(${Math.round(left)}px, ${Math.round(top)}px, 0)`;
      portal.style.opacity = '1';
    }

    function showFor(el) {
      if (!el) {
        hide();
        return;
      }
      if (!ensurePortalRefs()) return;

      // Disabled elements don't fire mouse events reliably.
      // (But if we got here, keep showing.)
      currentEl = el;
      if (raf) cancelAnimationFrame(raf);
      raf = requestAnimationFrame(() => positionFor(el));
    }

    function findTooltipEl(target) {
      if (!target || target.nodeType !== 1) return null;
      // closest() may throw for SVG / older browsers.
      try {
        const el = target.closest ? target.closest('[' + ATTR + ']') : null;
        if (!el) return null;
        // Resize handles are purely geometric affordances.  They may carry an
        // accessible label for keyboard/AT users, but must not render a hover
        // bubble that can remain detached from its modal.
        if (el.matches && el.matches('.modal-resizer, [data-tooltip-silent="1"], [data-xk-no-tooltip="1"]')) return null;
        if (SKIP_TAGS.has(el.tagName)) return null;
        // A listbox owns the disclosure affordance. Never let a legacy or
        // already-migrated tooltip cover the options while that trigger opens.
        if (el.getAttribute('aria-haspopup') === 'listbox') return null;
        // Skip empty tooltips
        const tip = normalizeText(el.getAttribute(ATTR));
        if (!tip) return null;
        return el;
      } catch (e) {
        return null;
      }
    }

    // Show a visual tooltip only after the pointer actually moves over its
    // owner.  ``mouseover`` also fires when a modal is inserted underneath a
    // stationary pointer, which made the close-button tooltip appear as soon
    // as some confirmation dialogs opened.  Labels remain available through
    // aria-label for keyboard and assistive-technology users.
    document.addEventListener(
      'pointermove',
      (e) => {
        if (e && e.pointerType && e.pointerType !== 'mouse') return;
        const el = findTooltipEl(e.target);
        if (!el) return;
        if (el === currentEl) return;
        showFor(el);
      },
      true
    );

    document.addEventListener(
      'mouseout',
      (e) => {
        if (!currentEl) return;
        // If moving within the same element, ignore.
        const related = e.relatedTarget;
        if (related && currentEl && currentEl.contains && currentEl.contains(related)) return;
        const still = related ? findTooltipEl(related) : null;
        if (still && still === currentEl) return;
        hide();
      },
      true
    );

    document.addEventListener(
      'focusin',
      (e) => {
        const el = findTooltipEl(e.target);
        if (el?.closest('dialog[open][data-keyboard-tooltips]') && el.matches(':focus-visible')) showFor(el);
      },
      true
    );

    document.addEventListener(
      'focusout',
      () => {
        hide();
      },
      true
    );

    // Hide on scroll/resize to avoid "floating" while user scrolls.
    window.addEventListener('scroll', hide, true);
    window.addEventListener('resize', hide, true);
    window.addEventListener('blur', hide, true);
    document.addEventListener('keydown', (e) => {
      if (e && e.key === 'Escape') hide();
    });
    document.addEventListener('pointerdown', hide, true);

    // Programmatic modal closes do not necessarily produce pointer/focus
    // events. Watch the lightweight class/style mutations used by the modal
    // controller and clear a tooltip whose owner is no longer visible.
    try {
      const visibilityObserver = new MutationObserver(() => {
        if (!currentEl) return;
        try {
          const ownerModal = currentEl.closest && currentEl.closest('.modal, dialog');
          if (!currentEl.getClientRects().length || currentEl.matches(':disabled') ||
              (ownerModal && !isTooltipOwnerVisible(ownerModal))) hide();
        } catch (e0) { hide(); }
      });
      visibilityObserver.observe(document.body || document.documentElement, {
        subtree: true,
        attributes: true,
        attributeFilter: ['class', 'style', 'hidden', 'open', 'disabled'],
      });
    } catch (e0) {}
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => {
      migrateTree(document);
      startObserver();
      startPortalTooltips();
    });
  } else {
    migrateTree(document);
    startObserver();
    startPortalTooltips();
  }
})();
