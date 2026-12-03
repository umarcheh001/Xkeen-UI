const activeAnimations = new WeakMap();
const MOTION_EASE = 'cubic-bezier(0.32, 0.72, 0, 1)';

function canAnimate(element) {
  return !!(element && element.isConnected && typeof element.animate === 'function'
    && !document.hidden
    && !window.matchMedia('(prefers-reduced-motion: reduce)').matches);
}

export function cancelAnimation(element) {
  const previous = element && activeAnimations.get(element);
  if (previous) previous.cancel();
  if (element) activeAnimations.delete(element);
}

function play(element, frames, duration) {
  if (!element) return;
  cancelAnimation(element);
  if (!canAnimate(element)) return;
  const animation = element.animate(frames, {
    duration,
    easing: MOTION_EASE,
    fill: 'both',
  });
  activeAnimations.set(element, animation);
  animation.finished.then(() => {
    if (activeAnimations.get(element) === animation) {
      animation.cancel();
      activeAnimations.delete(element);
    }
  }).catch(() => {});
  return animation;
}

export function animateScreenEnter(element) {
  play(element, [
    { opacity: 0.25, translate: '0 18px' },
    { opacity: 1, translate: '0 0' },
  ], 320);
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

export function animatePickerEnter(element, origin) {
  if (!element) return;
  play(element, [
    pickerOrigin(element, origin),
    { opacity: 1, translate: '0 0', scale: '1' },
  ], 260);
}

export function animateModalEnter(element) {
  play(element, [
    { opacity: 0.35, translate: '0 28px', scale: '0.96' },
    { opacity: 1, translate: '0 0', scale: '1' },
  ], 350);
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

export async function animatePickerLeave(element, origin) {
  if (!element) return;
  const style = getComputedStyle(element);
  const from = { opacity: style.opacity, translate: style.translate, scale: style.scale };
  cancelAnimation(element);
  const animation = play(element, [
    from,
    pickerOrigin(element, origin),
  ], 150);
  try { await animation?.finished; } catch (error) {}
}
