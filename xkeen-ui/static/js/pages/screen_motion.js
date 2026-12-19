import { MOBILE_LAYOUT_QUERY } from '../ui/responsive.js';

const activeAnimations = new Map();
const MOTION_EASE = 'cubic-bezier(0.32, 0.72, 0, 1)';
const mobileLayout = () => window.matchMedia(MOBILE_LAYOUT_QUERY).matches;
let motionPreference;

function canAnimate(element) {
  if (!motionPreference) {
    motionPreference = window.matchMedia('(prefers-reduced-motion: reduce)');
    motionPreference.addEventListener('change', event => {
      if (event.matches) [...activeAnimations.keys()].forEach(cancelAnimation);
    });
  }
  return !!(element && element.isConnected && typeof element.animate === 'function'
    && !document.hidden
    && !motionPreference.matches);
}

export function cancelAnimation(element) {
  const previous = element && activeAnimations.get(element);
  if (previous) previous.cancel();
  if (element) activeAnimations.delete(element);
}

function play(element, frames, duration, delay = 0) {
  if (!element) return;
  if (activeAnimations.has(element)) {
    const style = getComputedStyle(element);
    frames[0] = Object.fromEntries(Object.keys(frames[0]).map(key => [key, style[key]]));
  }
  cancelAnimation(element);
  if (!canAnimate(element)) return;
  const animation = element.animate(frames, {
    duration,
    delay,
    easing: MOTION_EASE,
    fill: 'both',
  });
  activeAnimations.set(element, animation);
  animation.finished.then(() => {
    if (activeAnimations.get(element) === animation) {
      animation.cancel();
      activeAnimations.delete(element);
    }
  }).catch(() => {
    if (activeAnimations.get(element) === animation) activeAnimations.delete(element);
  });
  return animation;
}

export function animateScreenEnter(element, direction = 0) {
  const mobile = mobileLayout();
  play(element, [
    { opacity: mobile ? 0.68 : 0.45, translate: direction && mobile ? `${Math.sign(direction) * 28}px 0` : '0 12px' },
    { opacity: 1, translate: '0 0' },
  ], mobile ? 260 : 320);
}

export async function animateScreenLeave(element) {
  if (!element) return;
  const style = getComputedStyle(element);
  const from = { opacity: style.opacity, translate: style.translate };
  const animation = play(element, [
    from,
    { opacity: 0.35, translate: '0 -8px' },
  ], 100);
  try { await animation?.finished; } catch (error) {}
}

function pickerOrigin(element, origin) {
  if (!origin) return { opacity: 0, translate: '0 18px', scale: '0.96' };
  const target = element.getBoundingClientRect();
  if (!target.width || !target.height) return { opacity: 0, translate: '0 18px', scale: '0.96' };
  return {
    opacity: 0,
    translate: `${origin.left + origin.width / 2 - target.left - target.width / 2}px ${origin.top + origin.height / 2 - target.top - target.height / 2}px`,
    scale: `${origin.width / target.width} ${origin.height / target.height}`,
  };
}

function pickerChildren(element) {
  return [
    element.querySelector('.xk-mihomo-picker-heading'),
    element.querySelector('.xk-mihomo-picker-current'),
    element.querySelector('.xk-mihomo-picker-search'),
    element.querySelector('.xk-mihomo-picker-options'),
  ].filter(Boolean);
}

function animatePickerChildren(element, closing = false) {
  const children = pickerChildren(element);
  children.forEach((child, index) => {
    const delay = closing ? 0 : Math.min(120, index * 24);
    const from = closing
      ? { opacity: getComputedStyle(child).opacity, translate: getComputedStyle(child).translate }
      : { opacity: 0, translate: '0 10px' };
    const to = closing
      ? { opacity: 0, translate: '0 4px' }
      : { opacity: 1, translate: '0 0' };
    play(child, [from, to], closing ? 150 : 260, delay);
  });
}

export function animatePickerEnter(element, origin) {
  if (!element) return;
  element.classList.remove('is-closing');
  animatePickerChildren(element);
  play(element, [
    { ...pickerOrigin(element, origin), '--xk-picker-backdrop-progress': '0', offset: 0 },
    { opacity: 1, translate: '0 0', scale: '1', '--xk-picker-backdrop-progress': '1' },
  ], 300);
}

export function animateModalEnter(element) {
  const drawer = element?.closest('.modal-drawer');
  play(element, [
    { opacity: 0.35, translate: drawer ? '32px 0' : '0 24px', scale: drawer ? '1' : '0.97' },
    { opacity: 1, translate: drawer ? '-2px 0' : '0 -2px', scale: '1', offset: 0.8 },
    { opacity: 1, translate: '0 0', scale: '1' },
  ], 380);
}

export function animateModalLayout(element, previous) {
  if (!canAnimate(element)) return;
  const next = element.getBoundingClientRect();
  if (!previous.width || !previous.height || !next.width || !next.height) return;
  const x = previous.left - next.left;
  const y = previous.top - next.top;
  const width = previous.width / next.width;
  const height = previous.height / next.height;
  if (Math.abs(x) + Math.abs(y) + Math.abs(previous.width - next.width)
    + Math.abs(previous.height - next.height) < 1) return;
  play(element, [
    { transformOrigin: 'top left', translate: `${x}px ${y}px`, scale: `${width} ${height}` },
    { transformOrigin: 'top left', translate: 'none', scale: 'none' },
  ], 260);
}

export function animateMenuEnter(element) {
  play(element, [
    { opacity: 0, transform: 'translateY(-6px) scale(0.98)' },
    { opacity: 1, transform: 'none' },
  ], 220);
}

export function animateDisclosureResize(element, previousHeight) {
  const height = element.getBoundingClientRect().height;
  if (Math.abs(previousHeight - height) < 1) return;
  play(element, [
    { height: `${previousHeight}px`, overflow: 'clip' },
    { height: `${height}px`, overflow: 'clip' },
  ], 260);
}

const collapsedBox = {
  height: '0px',
  paddingBlockStart: '0px',
  paddingBlockEnd: '0px',
  borderBlockStartWidth: '0px',
  borderBlockEndWidth: '0px',
  opacity: '0',
};

function disclosureBox(style) {
  return Object.fromEntries(Object.keys(collapsedBox).map(property => [property, style[property]]));
}

export function setDisclosureDisplay(body, header, open, { animate = true, openDisplay = 'block' } = {}) {
  const changed = (body.style.display !== 'none') !== open;
  const update = () => {
    if (!open && body.contains(document.activeElement)) header?.focus({ preventScroll: true });
    body.inert = !open;
    body.style.display = open ? openDisplay : 'none';
  };
  if (changed && animate) {
    return animateDisclosureChange(body, update);
  }
  if (changed) cancelAnimation(body);
  update();
}

export function animateDisclosureChange(body, update) {
  if (!canAnimate(body)) {
    cancelAnimation(body);
    update();
    return;
  }
  const before = getComputedStyle(body);
  const previousDisplay = before.display;
  const from = previousDisplay === 'none' ? collapsedBox : disclosureBox(before);
  cancelAnimation(body);
  update();
  const after = getComputedStyle(body);
  const open = after.display !== 'none';
  const display = open ? after.display : previousDisplay;
  if (display === 'none') return;
  const to = open ? disclosureBox(after) : collapsedBox;
  const distance = Math.abs(parseFloat(to.height) - parseFloat(from.height));
  if (!(distance > 0)) return;
  if (open && CSS.supports('height', 'calc-size(auto, size)')) {
    to.height = 'calc-size(auto, size)';
  }

  // Paint the closing frames after the disclosure has switched to its closed state.
  const visible = { display, overflow: 'clip' };
  const duration = (open ? 230 : 150) + Math.min(80, distance / 8);
  return play(body, [{ ...from, ...visible }, { ...to, ...visible }], duration);
}

export async function animatePickerLeave(element, origin) {
  if (!element) return;
  element.classList.add('is-closing');
  const style = getComputedStyle(element);
  const from = { opacity: style.opacity, translate: style.translate, scale: style.scale };
  animatePickerChildren(element, true);
  cancelAnimation(element);
  const animation = play(element, [
    { ...from, '--xk-picker-backdrop-progress': '1', offset: 0 },
    { ...pickerOrigin(element, origin), '--xk-picker-backdrop-progress': '0', offset: 1 },
  ], 220);
  try { await animation?.finished; } catch (error) {}
  element.classList.remove('is-closing');
}

const tabIndicators = new WeakMap();

export function syncTabIndicator(nav) {
  if (!nav) return;
  let sync = tabIndicators.get(nav);
  if (!sync) {
    sync = () => {
      const selected = nav.querySelector('button:is([aria-selected="true"], [aria-pressed="true"])');
      if (!selected || !nav.getBoundingClientRect().width || !selected.getBoundingClientRect().width) return;
      const box = selected.getBoundingClientRect();
      const host = nav.getBoundingClientRect();
      nav.style.setProperty('--xk-tab-x', `${box.left - host.left - nav.clientLeft + nav.scrollLeft}px`);
      nav.style.setProperty('--xk-tab-y', `${box.top - host.top - nav.clientTop + nav.scrollTop}px`);
      nav.style.setProperty('--xk-tab-width', `${selected.offsetWidth}px`);
      nav.style.setProperty('--xk-tab-height', `${selected.offsetHeight}px`);
      nav.classList.add('xk-motion-tabs');
      requestAnimationFrame(() => nav.classList.add('xk-motion-tabs-ready'));
    };
    tabIndicators.set(nav, sync);
    new ResizeObserver(sync).observe(nav);
    nav.addEventListener('scroll', sync, { passive: true });
  }
  sync();
}
