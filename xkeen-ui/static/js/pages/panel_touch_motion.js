import { MOBILE_LAYOUT_QUERY } from '../ui/responsive.js';

// Move the scrollport, never virtual rows: their offsets belong to the renderer.
const LISTS = '.fm-list, #xray-log-output, #mihomo-clash-logs-list, .xk-mihomo-connections-table-wrap';
const INPUTS = 'input, textarea, select, button, summary, a, [role="checkbox"], [role="button"], [contenteditable], .cm-editor, .monaco-editor, .xterm';
let initialized = false;

export function initPanelTouchMotion() {
  if (initialized) return;
  initialized = true;
  const mobile = matchMedia(MOBILE_LAYOUT_QUERY);
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  let gesture = null;
  let spring = null;

  function reset() {
    if (gesture) gesture.host.style.translate = gesture.translate;
    gesture = null;
    spring?.cancel();
    spring = null;
  }

  document.addEventListener('touchstart', event => {
    reset();
    // WebKit already supplies rubber-banding; keep its native edge gesture.
    if (!mobile.matches || reduced.matches || CSS.supports('-webkit-touch-callout', 'none') || event.touches.length !== 1
      || event.composedPath().some(node => node instanceof Element && node.matches(INPUTS))
      || !getSelection()?.isCollapsed) return;
    for (const node of event.composedPath()) {
      if (!(node instanceof HTMLElement)) continue;
      if (node.scrollHeight <= node.clientHeight + 1 || !/^(auto|scroll)$/.test(getComputedStyle(node).overflowY)) continue;
      // Nested editors and other scrollports keep their own gesture handling.
      if (!node.matches(LISTS) || node.getAnimations().length) return;
      const max = node.scrollHeight - node.clientHeight;
      const edge = node.scrollTop <= 1 ? 1 : node.scrollTop >= max - 1 ? -1 : 0;
      if (edge) gesture = { host: node, edge, x: event.touches[0].clientX, y: event.touches[0].clientY, translate: node.style.translate, offset: 0 };
      return;
    }
  }, { passive: true });

  document.addEventListener('touchmove', event => {
    if (!gesture) return;
    if (event.touches.length !== 1 || !gesture.host.isConnected) { reset(); return; }
    const dx = event.touches[0].clientX - gesture.x;
    const dy = event.touches[0].clientY - gesture.y;
    if (Math.abs(dx) > 10 && Math.abs(dx) > Math.abs(dy)) { reset(); return; }
    const max = gesture.host.scrollHeight - gesture.host.clientHeight;
    const atEdge = gesture.edge === 1 ? gesture.host.scrollTop <= 1 : gesture.host.scrollTop >= max - 1;
    if (!atEdge || dy * gesture.edge < 0) { reset(); return; }
    gesture.offset = gesture.edge * 18 * (1 - Math.exp(-Math.abs(dy) / 90));
    gesture.host.style.translate = `0 ${gesture.offset}px`;
  }, { passive: true });

  document.addEventListener('touchend', () => {
    if (!gesture) return;
    const { host, offset, translate } = gesture;
    host.style.translate = translate;
    gesture = null;
    if (!offset) return;
    const animation = host.animate([
      { translate: `0 ${offset}px`, easing: 'cubic-bezier(0.22, 0.8, 0.25, 1)' },
      { translate: `0 ${-offset * 0.1}px`, offset: 0.72, easing: 'ease-out' },
      { translate: getComputedStyle(host).translate },
    ], { duration: 360, fill: 'both' });
    spring = animation;
    animation.finished.then(() => {
      animation.cancel();
      if (spring === animation) spring = null;
    }).catch(() => {});
  }, { passive: true });

  document.addEventListener('touchcancel', reset, { passive: true });
  document.addEventListener('visibilitychange', () => { if (document.hidden) reset(); });
  document.addEventListener('xkeen:panel-view-changed', reset);
  document.addEventListener('click', reset, true);
  window.addEventListener('resize', reset, { passive: true });
  reduced.addEventListener('change', reset);
  mobile.addEventListener('change', reset);
}
