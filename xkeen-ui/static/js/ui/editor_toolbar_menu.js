import { iconHtml } from './operator_icons.js';
import { editorSpace, editorViewport, MOBILE_LAYOUT_QUERY, terminalOwnsViewport } from './responsive.js';

export function openMobileEditor(field, trigger, layout) {
  if (!field?.getClientRects().length || document.getElementById('xk-mobile-editor-dialog')) return;
  const dialog = document.createElement('dialog');
  dialog.id = 'xk-mobile-editor-dialog';
  dialog.setAttribute('aria-label', 'Редактор на весь экран');
  dialog.innerHTML = `<header><span>Редактор</span><button type="button" class="btn-secondary btn-icon" aria-label="Выйти из полного экрана">${iconHtml('fullscreen-exit')}</button></header><div class="xk-mobile-editor-canvas"></div>`;
  const home = document.createComment('editor field');
  const modal = field.closest('.modal, dialog');
  const viewport = window.visualViewport;
  const resize = () => {
    const { top, height } = editorViewport();
    dialog.style.setProperty('--xk-editor-viewport-top', `${top}px`);
    dialog.style.setProperty('--xk-editor-viewport-height', `${height}px`);
    layout?.();
  };
  const media = window.matchMedia(MOBILE_LAYOUT_QUERY);
  const rotate = () => { if (!media.matches) dialog.close(); };
  dialog.querySelector('button').addEventListener('click', () => dialog.close());
  dialog.addEventListener('keydown', event => {
    if (event.key !== 'Escape') return;
    event.stopPropagation();
    // Let the browser close the topmost native dialog.
  });
  dialog.addEventListener('close', () => {
    viewport?.removeEventListener('resize', resize);
    viewport?.removeEventListener('scroll', resize);
    window.removeEventListener('resize', resize);
    media.removeEventListener('change', rotate);
    home.replaceWith(field);
    dialog.remove();
    trigger?.focus({ preventScroll: true });
    requestAnimationFrame(resize);
  }, { once: true });
  field.before(home);
  dialog.querySelector('.xk-mobile-editor-canvas').appendChild(field);
  document.body.appendChild(dialog);
  dialog.showModal();
  viewport?.addEventListener('resize', resize);
  viewport?.addEventListener('scroll', resize);
  window.addEventListener('resize', resize);
  media.addEventListener('change', rotate);
  resize();

  if (!layout && modal) {
    const notify = () => document.dispatchEvent(new CustomEvent('xkeen-modal-resize', { detail: { modal: modal.id } }));
    requestAnimationFrame(notify);
    dialog.addEventListener('close', () => requestAnimationFrame(notify), { once: true });
  }
}

export function wireMobileEditorButtons(root) {
  root.addEventListener('click', event => {
    const button = event.target.closest('[data-mobile-editor-expand]');
    if (!button || !window.matchMedia(MOBILE_LAYOUT_QUERY).matches) return;
    const parent = root.querySelector(button.dataset.mobileEditorExpand);
    const field = [...parent?.querySelectorAll('.xkeen-cm6-host, .CodeMirror, .xk-monaco-editor, textarea') || []]
      .find(node => node.getClientRects().length);
    if (field) openMobileEditor(field, button);
  });
}

export function initEditorToolbarMenu(name) {
  const toolbar = document.getElementById(`${name}-editor-toolbar`);
  if (!toolbar || toolbar.dataset.menuWired) return;
  toolbar.dataset.menuWired = '1';
  const menu = toolbar.querySelector('details');
  const panel = menu.querySelector('.dt-log-menu-panel');
  const close = panel.querySelector('[data-xk-menu-close]');
  const editorHost = document.getElementById(`${name}-toolbar-host`);
  const engine = document.getElementById(`${name}-editor-engine-select`)?.closest('.xk-editor-engine');
  const section = document.createElement('div');
  section.className = 'terminal-menu-section xk-editor-tools-section';
  section.innerHTML = '<div class="terminal-menu-title">Редактор</div>';
  panel.insertBefore(section, panel.querySelector('.terminal-menu-section'));
  const moved = [
    engine,
    editorHost,
    toolbar.querySelector('[data-provider-check-core]'),
    name === 'mihomo' ? toolbar.closest('.xk-routing-topbar')?.querySelector('.xk-routing-fileblock') : null,
  ].filter(Boolean).map(node => {
    const marker = document.createComment('editor-toolbar-home');
    node.before(marker);
    return { node, marker };
  });
  const media = window.matchMedia(MOBILE_LAYOUT_QUERY);
  const topbar = toolbar.closest('.xk-routing-topbar');
  const quickActions = (name === 'mihomo'
    ? [['mihomo-profile-menu-btn', 'Импорт в Mihomo'], ['mihomo-validate-btn', 'Проверить конфигурацию']]
    : [])
    .map(([id, label]) => {
      const node = document.getElementById(id);
      if (!node) return null;
      node.setAttribute('aria-label', label);
      const marker = document.createComment('editor-quick-action-home');
      node.before(marker);
      return { node, marker };
    }).filter(Boolean);
  const file = name === 'routing' ? document.getElementById('routing-fragment-select') : null;
  const fileHome = document.createComment('editor-file-home');
  const fileButton = document.createElement('button');
  fileButton.type = 'button';
  fileButton.className = 'xk-editor-file-value';
  fileButton.appendChild(document.createElement('selectedcontent'));
  function syncFileValue() {
    if (file && media.matches && file.firstElementChild !== fileButton) file.prepend(fileButton);
  }
  if (file) {
    file.before(fileHome);
    // The fragment loader replaces all options; keep the native selected value slot.
    new MutationObserver(syncFileValue).observe(file, { childList: true });
  }
  function sync() {
    for (const { node, marker } of moved) {
      if (!media.matches) marker.after(node);
      else if (node === engine) close.before(node);
      else section.appendChild(node);
    }
    for (const { node, marker } of quickActions) {
      if (media.matches) toolbar.insertBefore(node, toolbar.querySelector('.mihomo-dns-btn'));
      else marker.after(node);
    }
    if (file) {
      file.classList.toggle('xk-editor-file-picker', media.matches);
      if (media.matches) { toolbar.prepend(file); syncFileValue(); }
      else { fileButton.remove(); fileHome.after(file); }
    }
    topbar?.classList.toggle('xk-editor-topbar-mobile', media.matches);
    menu.open = false;
    toolbar.classList.toggle('xk-editor-toolbar-mobile', media.matches);
    syncFullscreen();
  }

  // Close before running a command so search and dialogs can take focus.
  toolbar.addEventListener('click', event => {
    if (event.target.closest('button:not([data-xk-menu-close])')) menu.open = false;
  }, true);
  panel.addEventListener('change', event => {
    if (event.target.matches('.xk-editor-engine-select')) menu.open = false;
  });

  const fullscreen = toolbar.querySelector('.xk-editor-fullscreen-btn');
  const body = document.getElementById(`${name}-body`);
  const footer = document.createElement('div');
  footer.className = 'xk-editor-mobile-status';
  const feedback = ['editor-meta', 'error', 'status'].map(suffix => {
    const node = document.getElementById(`${name}-${suffix}`);
    if (!node) return null;
    const marker = document.createComment('editor-feedback-home');
    node.before(marker);
    return { node, marker };
  }).filter(Boolean);

  function syncViewport() {
    if (!media.matches || !body.isConnected || terminalOwnsViewport()) return;
    const { top, height: available, keyboard } = editorViewport();
    const root = document.documentElement;
    root.style.setProperty('--xk-editor-viewport-top', `${top}px`);
    root.style.setProperty('--xk-editor-viewport-height', `${available}px`);
    if (restore) {
      root.style.setProperty('--xk-editor-footer-height', `${footer.getBoundingClientRect().height}px`);
    } else {
      const canvas = [...body.querySelectorAll(':scope > .xkeen-cm6-host, :scope > .xk-monaco-editor')].find(node => node.getBoundingClientRect().width);
      if (!canvas) return;
      // Include gaps and wrapped diagnostics. The bottom navigation is behind the keyboard.
      const bottom = canvas.getBoundingClientRect().bottom;
      const feedbackHeight = Math.max(0, ...feedback.map(({ node }) => node.getBoundingClientRect().bottom - bottom));
      const height = editorSpace(canvas, feedbackHeight + (keyboard ? 6 : 100), keyboard ? 96 : 160);
      body.style.setProperty('--xk-editor-mobile-height', `${height}px`);
    }
  }
  // The keyboard resizes the visual viewport without resizing the layout viewport.
  window.visualViewport?.addEventListener('resize', syncViewport);
  window.visualViewport?.addEventListener('scroll', syncViewport);
  // Revealing the caret after rotation can also scroll the document itself.
  window.addEventListener('scroll', () => {
    if (media.matches && !restore && editorViewport().keyboard && body.matches(':focus-within')) syncViewport();
  }, { passive: true });
  window.addEventListener('resize', syncViewport);
  window.addEventListener('xkeen:terminal-hidden', syncViewport);
  const sizeObserver = new ResizeObserver(syncViewport);
  sizeObserver.observe(body);
  sizeObserver.observe(footer);
  let restore = null;
  function syncFullscreen() {
    const active = media.matches && !!document.querySelector(`#${name}-editor-monaco.is-fullscreen, .CodeMirror-fullscreen[data-xkeen-diff-scope="${name}"]`);
    if (active === !!restore) return;
    if (active) {
      restore = document.createComment('editor-toolbar-fullscreen');
      toolbar.before(restore);
      document.body.appendChild(toolbar);
      feedback.forEach(({ node }) => footer.appendChild(node));
      document.body.appendChild(footer);
    } else {
      restore.replaceWith(toolbar);
      restore = null;
      feedback.forEach(({ node, marker }) => marker.after(node));
      footer.remove();
    }
    toolbar.classList.toggle('is-editor-fullscreen', active);
    document.body.classList.toggle('xk-editor-fullscreen', !!document.querySelector('body > .xk-editor-toolbar-mobile.is-editor-fullscreen'));
    fullscreen.innerHTML = iconHtml(active ? 'fullscreen-exit' : 'fullscreen');
    fullscreen.setAttribute('aria-label', active ? 'Выйти из полного экрана' : 'Полный экран');
    syncViewport();
  }
  // Both editor runtimes portal their fullscreen canvas to body.
  new MutationObserver(syncFullscreen).observe(document.body, { childList: true });
  media.addEventListener('change', sync);
  sync();
}
