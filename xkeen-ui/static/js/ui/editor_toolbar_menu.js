import { iconHtml } from './operator_icons.js';
import { MOBILE_LAYOUT_QUERY } from './responsive.js';

export function initEditorToolbarMenu(name) {
  const toolbar = document.getElementById(`${name}-editor-toolbar`);
  if (!toolbar || toolbar.dataset.menuWired) return;
  toolbar.dataset.menuWired = '1';
  const menu = toolbar.querySelector('details');
  const panel = menu.querySelector('.dt-log-menu-panel');
  const section = document.createElement('div');
  section.className = 'terminal-menu-section xk-editor-tools-section';
  section.innerHTML = '<div class="terminal-menu-title">Редактор</div>';
  panel.insertBefore(section, panel.querySelector('.terminal-menu-section'));
  const moved = [
    document.getElementById(`${name}-editor-engine`),
    document.getElementById(`${name}-toolbar-host`),
    toolbar.querySelector('[data-provider-check-core]'),
    name === 'mihomo' ? toolbar.closest('.xk-routing-topbar')?.querySelector('.xk-routing-fileblock') : null,
  ].filter(Boolean).map(node => {
    const marker = document.createComment('editor-toolbar-home');
    node.before(marker);
    return { node, marker };
  });
  const media = window.matchMedia(MOBILE_LAYOUT_QUERY);
  const topbar = toolbar.closest('.xk-routing-topbar');
  const quickActions = (name === 'routing'
    ? [['routing-reset-btn', 'Откатить изменения']]
    : [['mihomo-import-source-btn', 'Добавить узел'], ['mihomo-hwid-source-btn', 'HWID-подписка'], ['mihomo-validate-btn', 'Проверить конфигурацию']])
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
      if (media.matches) section.appendChild(node);
      else marker.after(node);
    }
    for (const { node, marker } of quickActions) {
      if (media.matches) toolbar.insertBefore(node, toolbar.querySelector('.routing-dns-over-vless-toolbar-btn, .mihomo-dns-btn'));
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
    if (!media.matches) return;
    const viewport = window.visualViewport;
    const top = viewport?.offsetTop || 0;
    const available = viewport?.height || window.innerHeight;
    const root = document.documentElement;
    root.style.setProperty('--xk-editor-viewport-top', `${top}px`);
    root.style.setProperty('--xk-editor-viewport-height', `${available}px`);
    if (restore) {
      root.style.setProperty('--xk-editor-footer-height', `${footer.getBoundingClientRect().height}px`);
    } else {
      const canvas = [...body.querySelectorAll(':scope > .xkeen-cm6-host, :scope > .xk-monaco-editor')].find(node => node.getBoundingClientRect().width);
      if (!canvas) return;
      const feedbackHeight = feedback.reduce((height, { node }) => height + node.getBoundingClientRect().height, 0);
      const height = Math.max(160, available - Math.max(0, canvas.getBoundingClientRect().top - top) - feedbackHeight - 100);
      body.style.setProperty('--xk-editor-mobile-height', `${Math.round(height)}px`);
    }
  }
  // The keyboard resizes the visual viewport without resizing the layout viewport.
  window.visualViewport?.addEventListener('resize', syncViewport);
  window.visualViewport?.addEventListener('scroll', syncViewport);
  window.addEventListener('resize', syncViewport);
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
    fullscreen.innerHTML = iconHtml(active ? 'fullscreen-exit' : 'fullscreen');
    fullscreen.setAttribute('aria-label', active ? 'Выйти из полного экрана' : 'Полный экран');
    syncViewport();
  }
  // Both editor runtimes portal their fullscreen canvas to body.
  new MutationObserver(syncFullscreen).observe(document.body, { childList: true });
  media.addEventListener('change', sync);
  sync();
}
