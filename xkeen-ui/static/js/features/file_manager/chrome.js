import { getFileManagerNamespace } from '../file_manager_namespace.js';
import { iconHtml } from '../../ui/operator_icons.js';
import { MOBILE_LAYOUT_QUERY } from '../../ui/responsive.js';
import { animateScreenEnter, syncTabIndicator } from 'xk-core/js/pages/screen_motion.js';

(() => {
  'use strict';

  window.XKeen = window.XKeen || {};
  const XKeen = window.XKeen;
  const FM = getFileManagerNamespace();
  const C = FM.common || {};

  // --- tiny DOM helpers (local to this module)
  function el(id) {
    try { return document.getElementById(id); } catch (e) { return null; }
  }
  function qs(sel, root) {
    try { return (root || document).querySelector(sel); } catch (e) { return null; }
  }

  // LocalStorage key for geometry
  const LS_GEOM = (FM.prefs && FM.prefs.keys && FM.prefs.keys.geom) || 'xkeen.fm.geom_v3';

  function lsGet(key) {
    try {
      if (FM.prefs && typeof FM.prefs.lsGet === 'function') return FM.prefs.lsGet(key);
      return localStorage.getItem(key);
    } catch (e) {
      return null;
    }
  }
  function lsSet(key, val) {
    try {
      if (FM.prefs && typeof FM.prefs.lsSet === 'function') return FM.prefs.lsSet(key, val);
      localStorage.setItem(key, String(val));
    } catch (e) {}
  }

  // -------------------------- fullscreen --------------------------
  // Fullscreen is implemented as a CSS class on the file manager card.
  let isFs = false;

  function cardEl() {
    try {
      const view = el('view-files');
      if (!view) return null;
      return qs('.fm-card', view);
    } catch (e) {
      return null;
    }
  }

  function syncScrollLock() {
    try {
      if (C && typeof C.syncBodyScrollLock === 'function') return C.syncBodyScrollLock(isFs);
    } catch (e) {}
    try { document.body.classList.toggle('modal-open', !!isFs); } catch (e2) {}
  }

  function updateFullscreenBtn() {
    const btn = el('fm-fullscreen-btn');
    if (!btn) return;
    if (isFs) {
      btn.innerHTML = iconHtml('fullscreen-exit');
      btn.title = 'Восстановить';
      btn.setAttribute('aria-label', 'Восстановить');
    } else {
      btn.innerHTML = iconHtml('fullscreen');
      btn.title = 'Полный экран';
      btn.setAttribute('aria-label', 'Полный экран');
    }
  }

  function setFullscreen(on) {
    const card = cardEl();
    if (!card) return;
    isFs = !!on;
    try { card.classList.toggle('is-fullscreen', isFs); } catch (e) {}
    updateFullscreenBtn();
    syncScrollLock();
  }

  function toggleFullscreen() {
    setFullscreen(!isFs);
  }

  function isFullscreen() {
    return !!isFs;
  }

  // Called when the card is created/re-rendered and we need to re-sync internal state.
  function syncFromDom() {
    try {
      const card = cardEl();
      isFs = !!(card && card.classList && card.classList.contains('is-fullscreen'));
      updateFullscreenBtn();
      syncScrollLock();
    } catch (e) {}
  }

  // -------------------------- card geometry (persisted resize) --------------------------
  const GEOM = {
    minH: 420,
    // Height may exceed the default clamp on tall screens, but remains bounded
    // by the operator workspace CSS so the footer never leaves the scrollport.
    maxH: 4096,
  };

  let geomTouched = false;
  let geomAppliedOnce = false;
  let geomSaveTimer = null;
  let geomRO = null;
  function canResizeNow() {
    try {
      if (isFs) return false;
      if (window.matchMedia && window.matchMedia('(max-width: 920px)').matches) return false;
      return true;
    } catch (e) {
      return !isFs;
    }
  }

  function readGeom() {
    const raw = lsGet(LS_GEOM);
    if (!raw) return null;
    try {
      const j = JSON.parse(raw);
      if (!j || typeof j !== 'object') return null;
      const h = Number(j.h);
      if (!Number.isFinite(h) || h < GEOM.minH) return null;
      return { h };
    } catch (e) {
      return null;
    }
  }

  function clampGeom(g) {
    if (!g) return null;
    let h = Number(g.h);
    if (!Number.isFinite(h)) return null;

    const maxH = Math.max(GEOM.minH, GEOM.maxH);
    if (h < GEOM.minH) h = GEOM.minH;
    if (Number.isFinite(maxH) && maxH > 0 && h > maxH) h = maxH;
    return { h };
  }

  function applyGeom(g) {
    const card = cardEl();
    if (!card || !g) return;
    if (!canResizeNow()) return;

    const gg = clampGeom(g);
    if (!gg) return;

    try {
      card.style.height = Math.round(gg.h) + 'px';
    } catch (e) {}
  }

  function saveGeomNow() {
    if (!canResizeNow()) return;
    const card = cardEl();
    if (!card) return;

    let r = null;
    try { r = card.getBoundingClientRect(); } catch (e) { r = null; }
    if (!r || !Number.isFinite(r.height)) return;

    const h = Math.round(r.height);
    if (h < GEOM.minH) return;

    const geom = clampGeom({ h });
    if (!geom) return;

    geomTouched = true;
    try { lsSet(LS_GEOM, JSON.stringify(geom)); } catch (e) {}
  }

  function scheduleSaveGeom() {
    if (!geomTouched) return;
    if (geomSaveTimer) {
      try { clearTimeout(geomSaveTimer); } catch (e) {}
    }
    geomSaveTimer = setTimeout(() => {
      geomSaveTimer = null;
      saveGeomNow();
    }, 180);
  }

  function wireGeomPersistence() {
    const card = cardEl();
    if (!card) return;

    // Width follows the responsive workspace.  Remove legacy inline geometry
    // before reading the persisted height so an older left/right resize can no
    // longer leave the card shifted or wider than the viewport.
    try {
      card.style.removeProperty('width');
      card.style.removeProperty('--fm-shift-x');
    } catch (e) {}

    // avoid double-wire
    try {
      if (card.dataset && card.dataset.fmGeomWire === '1') return;
      if (card.dataset) card.dataset.fmGeomWire = '1';
    } catch (e) {}

    const stored = readGeom();
    geomTouched = !!stored;

    if (stored && canResizeNow()) {
      applyGeom(stored);
      geomAppliedOnce = true;
    }

    // Save resize changes (native and custom handles).
    try {
      if (window.ResizeObserver) {
        geomRO = new ResizeObserver(() => {
          if (!canResizeNow()) return;
          if (!geomTouched) {
            try {
              const hasInline = !!(card.style && card.style.height);
              if (!hasInline) return;
              geomTouched = true;
            } catch (e) { return; }
          }
          scheduleSaveGeom();
        });
        geomRO.observe(card);
      }
    } catch (e) {}

    // Apply stored geometry later when viewport becomes wide enough.
    try {
      window.addEventListener('resize', () => {
        if (geomAppliedOnce) return;
        const g = readGeom();
        if (!g) return;
        if (!canResizeNow()) return;
        applyGeom(g);
        geomAppliedOnce = true;
      }, { passive: true });
    } catch (e) {}
  }

  // -------------------------- vertical resize handle --------------------------
  function wireResizeHandles() {
    const card = cardEl();
    if (!card) return;

    // Clean up side handles left by an older runtime/HMR session. Horizontal
    // resize is intentionally disabled: the card always fits its workspace.
    try {
      ['.fm-resize-handle-left', '.fm-resize-handle-right'].forEach((selector) => {
        const handle = qs(selector, card);
        if (handle) handle.remove();
      });
    } catch (e) {}

    const handles = [
      { side: 'bottom', className: 'fm-resize-handle-bottom', cursor: 'ns-resize' },
    ];

    handles.forEach((cfg) => {
      let handle = qs('.' + cfg.className, card);
      if (!handle) {
        try {
          handle = document.createElement('div');
          handle.className = cfg.className;
          handle.setAttribute('aria-hidden', 'true');
          card.appendChild(handle);
        } catch (e) {
          return;
        }
      }

      try {
        if (handle.dataset && handle.dataset.fmWire === '1') return;
        if (handle.dataset) handle.dataset.fmWire = '1';
      } catch (e) {}

      let dragging = false;
      let startY = 0;
      let startH = 0;
      let prevBodyUserSelect = '';
      let prevBodyCursor = '';

      function startDrag(ev) {
        try {
          if (!canResizeNow()) return;
          if (ev && ev.pointerType === 'mouse' && ev.button !== 0) return;
          const r = card.getBoundingClientRect();
          startY = ev.clientY;
          startH = r.height;

          card.style.height = Math.round(startH) + 'px';

          dragging = true;
          geomTouched = true;

          prevBodyUserSelect = document.body.style.userSelect || '';
          prevBodyCursor = document.body.style.cursor || '';
          document.body.style.userSelect = 'none';
          document.body.style.cursor = cfg.cursor;

          try { handle.setPointerCapture(ev.pointerId); } catch (e) {}
          ev.preventDefault();
          ev.stopPropagation();
        } catch (e) {}
      }

      function onMove(ev) {
        if (!dragging) return;
        try {
          const dy = ev.clientY - startY;

          const geom = clampGeom({ h: startH + dy });
          if (!geom) return;

          card.style.height = Math.round(geom.h) + 'px';

          ev.preventDefault();
          ev.stopPropagation();
        } catch (e) {}
      }

      function endDrag(ev) {
        if (!dragging) return;
        dragging = false;
        try {
          document.body.style.userSelect = prevBodyUserSelect;
          document.body.style.cursor = prevBodyCursor;
        } catch (e) {}

        try {
          if (ev) {
            ev.preventDefault();
            ev.stopPropagation();
          }
        } catch (e) {}

        try {
          geomTouched = true;
          scheduleSaveGeom();
        } catch (e) {}
      }

      handle.addEventListener('pointerdown', startDrag, { passive: false });
      handle.addEventListener('pointermove', onMove, { passive: false });
      handle.addEventListener('pointerup', endDrag, { passive: false });
      handle.addEventListener('pointercancel', endDrag, { passive: false });
      handle.addEventListener('lostpointercapture', endDrag, { passive: false });
    });
  }

  let mobileWorkspace = null;

  function syncMobileWorkspace() {
    mobileWorkspace?.sync();
  }

  function initMobileWorkspace() {
    const root = el('fm-root');
    const card = cardEl();
    const S = FM.state?.S;
    if (!root || !card || !S || mobileWorkspace) return;
    const media = window.matchMedia(MOBILE_LAYOUT_QUERY);
    const menu = qs('.fm-mobile-menu', card);
    const menuPanel = qs('.fm-mobile-menu-panel', menu);
    const menuActions = qs('.fm-mobile-menu-actions', menu);
    const tabs = [...card.querySelectorAll('[data-fm-side]')];
    const scroll = { left: 0, right: 0 };
    const paths = {};
    let lastSide = S.activeSide;
    const moves = ['fm-mkdir-btn', 'fm-touch-btn', 'fm-upload-btn', 'fm-download-btn', 'fm-clear-trash-active-btn', 'fm-volumes-btn', 'fm-ops-btn', 'fm-terminal-here-btn', 'fm-dotfiles-wrap', 'fm-help-btn', 'fm-editor-engine'].map(id => {
      const node = el(id);
      if (!node) return null;
      if (node.classList.contains('btn-icon')) {
        const label = document.createElement('span');
        label.className = 'fm-mobile-control-label';
        label.textContent = node.getAttribute('aria-label') || node.title;
        node.append(label);
      }
      const home = document.createComment('desktop file control');
      node.before(home);
      return { node, home, host: id === 'fm-editor-engine' ? qs('#fm-editor-modal .modal-body') : menuActions };
    }).filter(Boolean);
    const copy = qs('[data-fm-mobile-action="copy"]', card);
    const move = qs('[data-fm-mobile-action="move"]', card);
    let quickMode = '';

    function viewport() {
      if (!media.matches || !card.getBoundingClientRect().width) return;
      const top = window.visualViewport?.offsetTop || 0;
      const height = window.visualViewport?.height || innerHeight;
      const style = document.documentElement.style;
      style.setProperty('--xk-fm-viewport-top', `${top}px`);
      style.setProperty('--xk-fm-viewport-height', `${height}px`);
      const headerBottom = isFs ? top : (qs('.panel-header-shell')?.getBoundingClientRect().bottom || top);
      style.setProperty('--xk-fm-menu-top', `${Math.max(top + 8, Math.min(headerBottom + 8, top + height - 160))}px`);
      if (!isFs) style.setProperty('--xk-fm-card-height', `${Math.max(220, height - Math.max(0, card.getBoundingClientRect().top - top) - 12)}px`);
    }

    function closeMenu(focus = false) {
      menu.open = false;
      menuPanel.hidePopover?.();
      if (focus) menu.querySelector('summary').focus({ preventScroll: true });
    }
    function syncMenu() {
      if (menu.open && media.matches) {
        viewport();
        FM.contextMenu?.hide();
        if (menuPanel.showPopover && !menuPanel.matches(':popover-open')) menuPanel.showPopover();
        menuPanel.scrollTop = 0;
      } else menuPanel.hidePopover?.();
    }
    menu.addEventListener('toggle', event => {
      if (event.target === menu) syncMenu();
    });
    document.addEventListener('pointerdown', event => {
      if (menu.open && !menu.contains(event.target)) closeMenu();
    });
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape' && menu.open) {
        event.preventDefault();
        closeMenu(true);
      }
    });
    document.addEventListener('xkeen:panel-view-changed', () => closeMenu());

    function sync() {
      const side = S.activeSide;
      const active = S.panels[side];
      const other = S.panels[side === 'left' ? 'right' : 'left'];
      card.classList.toggle('is-mobile-workspace', media.matches);
      for (const { node, home, host } of moves) {
        if (media.matches && node.parentElement !== host) host.append(node);
        else if (!media.matches && node.parentElement !== home.parentElement) home.after(node);
      }
      for (const tab of tabs) {
        const key = tab.dataset.fmSide;
        const panel = FM.state.panelDom(key);
        const p = S.panels[key];
        const count = p.selected.size;
        tab.querySelector('strong').textContent = `${key === 'left' ? 'Левая' : 'Правая'}${count ? ` · ${count}` : ''}`;
        tab.querySelector('span').textContent = p.cwd;
        tab.title = p.cwd;
        tab.setAttribute('aria-selected', String(key === side));
        tab.tabIndex = key === side ? 0 : -1;
        panel.root.inert = media.matches && key !== side;
        if (paths[key] !== p.cwd) scroll[key] = 0;
        paths[key] = p.cwd;
      }
      for (const button of menu.querySelectorAll('[data-fm-mobile-bookmark]')) button.disabled = active.target !== 'local';
      if (media.matches) syncTabIndicator(qs('.fm-mobile-panels', card));
      if (side !== lastSide) {
        FM.state.panelDom(side).list.scrollTop = scroll[side];
        if (media.matches) animateScreenEnter(FM.state.panelDom(side).list, side === 'right' ? 1 : -1);
        lastSide = side;
      }
      const lite = !!S.liteMode;
      const mode = lite ? 'transfer' : 'panels';
      if (quickMode !== mode) {
        quickMode = mode;
        copy.innerHTML = `${iconHtml(lite ? 'upload' : 'duplicate')}<span>${lite ? 'Загрузить' : 'Копировать'}</span>`;
        move.innerHTML = `${iconHtml(lite ? 'download' : 'transfer')}<span>${lite ? 'Скачать' : 'Перенести'}</span>`;
      }
      const disconnected = (active.target === 'remote' && !active.sid) || (other.target === 'remote' && !other.sid);
      copy.disabled = lite ? !!S.openBusy : (!active.selected.size || disconnected || S.openBusy);
      move.disabled = !active.selected.size || (!lite && disconnected) || S.openBusy;
      const destination = qs('.fm-mobile-destination', card);
      destination.textContent = lite ? `Текущая папка: ${active.cwd}` : `В ${side === 'left' ? 'правую' : 'левую'} панель: ${other.cwd}`;
      destination.title = destination.textContent;
      const sort = S.prefs.sort || { key: 'name', dir: 'asc' };
      el('fm-mobile-sort').value = `${sort.key}:${sort.dir}`;
      viewport();
    }

    function activate(side) {
      scroll[S.activeSide] = FM.state.panelDom(S.activeSide).list.scrollTop;
      FM.contextMenu?.hide();
      FM.state.setActiveSide(side);
    }
    tabs.forEach(tab => {
      const panelId = `fm-panel-${tab.dataset.fmSide}`;
      FM.state.panelDom(tab.dataset.fmSide).root.id = panelId;
      tab.setAttribute('aria-controls', panelId);
      tab.addEventListener('click', () => activate(tab.dataset.fmSide));
      tab.addEventListener('keydown', event => {
        if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
        event.preventDefault();
        const next = event.key === 'ArrowLeft' || event.key === 'Home' ? 'left' : 'right';
        activate(next);
        tabs.find(button => button.dataset.fmSide === next).focus();
      });
    });
    for (const side of ['left', 'right']) {
      const pd = FM.state.panelDom(side);
      pd.list.addEventListener('scroll', () => { if (S.activeSide === side) scroll[side] = pd.list.scrollTop; }, { passive: true });
    }
    card.addEventListener('click', event => {
      const action = event.target.closest('[data-fm-mobile-action]')?.dataset.fmMobileAction;
      if (action === 'select') {
        if (S.panels[S.activeSide].selected.size) FM.selection.clearSelectionExcept(S.activeSide, '');
        else FM.selection.selectAllVisible(S.activeSide);
      } else if (action === 'copy' || action === 'move') {
        if (S.liteMode) el(action === 'copy' ? 'fm-upload-btn' : 'fm-download-btn').click();
        else void FM.ops.runCopyMove(action);
      } else if (action === 'menu') {
        const p = S.panels[S.activeSide];
        const item = p.items.find(item => item.name === p.focusName);
        FM.contextMenu.wireGlobal();
        FM.contextMenu.show({ side: S.activeSide, name: item?.name || '', hasRow: !!item, isDir: item?.type === 'dir' || (item?.type === 'link' && item.link_dir), x: innerWidth / 2, y: innerHeight / 2 });
      }
      if (event.target.closest('[data-fm-mobile-close]')) closeMenu(true);
      const bookmark = event.target.closest('[data-fm-mobile-bookmark]');
      if (bookmark) FM.state.panelDom(S.activeSide).root.querySelector(`.fm-bookmarks-${bookmark.dataset.fmMobileBookmark}`).click();
      if (menu.contains(event.target) && event.target.closest('button:not([data-fm-mobile-close])')) closeMenu();
    });
    el('fm-mobile-sort').addEventListener('change', event => {
      const [key, dir] = event.target.value.split(':');
      S.prefs.sort = { ...S.prefs.sort, key, dir };
      FM.prefs.saveSortPref(S.prefs.sort);
      FM.render.renderPanel('left');
      FM.render.renderPanel('right');
    });

    let gesture = null;
    let suppressClick = 0;
    root.addEventListener('pointerdown', event => {
      suppressClick = 0;
      gesture = null;
      if (!media.matches || event.pointerType !== 'touch' || !event.isPrimary || event.clientX < 24 || event.clientX > innerWidth - 24 || event.target.closest('input, select, button, summary')) return;
      gesture = { x: event.clientX, y: event.clientY, time: performance.now() };
    });
    root.addEventListener('pointercancel', () => { gesture = null; });
    root.addEventListener('pointerup', event => {
      if (!gesture) return;
      const dx = event.clientX - gesture.x, dy = event.clientY - gesture.y;
      if (Math.abs(dx) > 60 && Math.abs(dx) > Math.abs(dy) * 1.5 && performance.now() - gesture.time < 800) {
        activate(dx < 0 ? 'right' : 'left');
        suppressClick = performance.now() + 300;
      }
      gesture = null;
    });
    root.addEventListener('click', event => {
      if (performance.now() >= suppressClick) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      suppressClick = 0;
    }, true);
    media.addEventListener('change', () => { closeMenu(); sync(); });
    window.visualViewport?.addEventListener('resize', viewport);
    window.visualViewport?.addEventListener('scroll', viewport);
    new ResizeObserver(viewport).observe(card);
    mobileWorkspace = { sync };
    sync();
    syncMenu();
  }

  FM.chrome = {
    initMobileWorkspace,
    syncMobileWorkspace,
    cardEl,
    // fullscreen
    setFullscreen,
    toggleFullscreen,
    isFullscreen,
    syncFromDom,
    // geometry
    wireGeomPersistence,
    wireResizeHandles,
    wireLeftResizeHandle: wireResizeHandles,
  };
})();
