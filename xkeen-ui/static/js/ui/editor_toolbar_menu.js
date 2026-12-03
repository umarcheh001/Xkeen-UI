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
  ].filter(Boolean).map(node => {
    const marker = document.createComment('editor-toolbar-home');
    node.before(marker);
    return { node, marker };
  });
  const media = window.matchMedia(MOBILE_LAYOUT_QUERY);
  function sync() {
    for (const { node, marker } of moved) {
      if (media.matches) section.appendChild(node);
      else marker.after(node);
    }
    menu.open = false;
    toolbar.classList.toggle('xk-editor-toolbar-mobile', media.matches);
    syncFullscreen();
  }

  // Close before running a command so search and dialogs can take focus.
  panel.addEventListener('click', event => {
    if (event.target.closest('button:not([data-xk-menu-close])')) menu.open = false;
  }, true);
  panel.addEventListener('change', event => {
    if (event.target.matches('.xk-editor-engine-select')) menu.open = false;
  });

  const fullscreen = toolbar.querySelector('.xk-editor-fullscreen-btn');
  let restore = null;
  function syncFullscreen() {
    const active = media.matches && !!document.querySelector(`#${name}-editor-monaco.is-fullscreen, .CodeMirror-fullscreen[data-xkeen-diff-scope="${name}"]`);
    if (active === !!restore) return;
    if (active) {
      restore = document.createComment('editor-toolbar-fullscreen');
      toolbar.before(restore);
      document.body.appendChild(toolbar);
    } else {
      restore.replaceWith(toolbar);
      restore = null;
    }
    toolbar.classList.toggle('is-editor-fullscreen', active);
    fullscreen.innerHTML = iconHtml(active ? 'fullscreen-exit' : 'fullscreen');
    fullscreen.setAttribute('aria-label', active ? 'Выйти из полного экрана' : 'Полный экран');
  }
  // Both editor runtimes portal their fullscreen canvas to body.
  new MutationObserver(syncFullscreen).observe(document.body, { childList: true });
  media.addEventListener('change', sync);
  sync();
}
