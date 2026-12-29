// Keep aligned with the mobile header/workspace CSS, including rotated phones.
export const MOBILE_LAYOUT_QUERY = '(max-width: 720px), (max-height: 520px) and (pointer: coarse)';

// The terminal sizes itself locally. Updating inherited viewport variables
// behind it would restyle the entire panel on every keyboard animation frame.
export function terminalOwnsViewport() {
  const overlay = document.getElementById('terminal-overlay');
  return !!overlay && overlay.style.display !== 'none' && !document.body.classList.contains('modal-open');
}

export function editorViewport() {
  const viewport = window.visualViewport;
  const height = viewport?.height || window.innerHeight;
  return { top: viewport?.offsetTop || 0, height, keyboard: window.innerHeight - height > 80 };
}

export function editorSpace(field, reserved, minimum = 160) {
  const { top, height } = editorViewport();
  return Math.max(minimum, Math.round(height - Math.max(0, field.getBoundingClientRect().top - top) - reserved));
}

export function trackMobileOverlayPosition(header, media) {
  function update() {
    if (!media.matches || !header.isConnected || terminalOwnsViewport()) return;
    const { top: viewportTop, height } = editorViewport();
    const bottom = Math.floor(viewportTop + height);
    const headerBottom = Math.round(header.getBoundingClientRect().bottom);
    const top = Math.max(Math.ceil(viewportTop) + 12, Math.min(headerBottom + 8, bottom - 160));
    document.body.style.setProperty('--xk-mobile-menu-top', `${top}px`);
    document.body.style.setProperty('--xk-mobile-viewport-bottom', `${bottom}px`);
  }
  let frame = 0;
  function schedule() {
    if (!media.matches || !header.isConnected || frame) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      update();
    });
  }
  window.addEventListener('resize', schedule);
  window.addEventListener('xkeen:terminal-hidden', schedule);
  window.addEventListener('scroll', schedule, { passive: true });
  window.visualViewport?.addEventListener('resize', schedule);
  window.visualViewport?.addEventListener('scroll', schedule);
  new ResizeObserver(schedule).observe(header);
  media.addEventListener('change', update);
  update();
  return update;
}
