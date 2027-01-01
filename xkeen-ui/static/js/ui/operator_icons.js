import { OPERATOR_HEADER_ICONS, OPERATOR_ICON_NAMES, OPERATOR_SPRITE_VERSION } from './operator_icons_manifest.js';

window.XKeen = window.XKeen || {};
const XKeen = window.XKeen;
XKeen.ui = XKeen.ui || {};

const SPRITE_URL = `/static/icons/operator.svg?v=${OPERATOR_SPRITE_VERSION}`;
const SAFE_ICON_NAME = /^[a-z0-9-]+$/;
const KNOWN_ICON_NAMES = new Set(OPERATOR_ICON_NAMES);

function iconHref(name) {
  const value = String(name || '').trim().toLowerCase();
  if (!SAFE_ICON_NAME.test(value) || !KNOWN_ICON_NAMES.has(value)) return `${SPRITE_URL}#xk-help`;
  return `${SPRITE_URL}#xk-${value}`;
}

function iconHtml(name, className = '') {
  const extraClass = String(className || '').trim();
  const classes = ['xk-action-icon', extraClass].filter(Boolean).join(' ');
  // These controls move between screens. An external <use> can stay empty after a move.
  const key = String(name || '').trim().toLowerCase();
  const glyph = KNOWN_ICON_NAMES.has(key) && OPERATOR_HEADER_ICONS[key];
  if (glyph) {
    return `<svg class="${classes}" aria-hidden="true" focusable="false" viewBox="0 0 24 24" data-xk-icon="${key}">${glyph}</svg>`;
  }
  return `<svg class="${classes}" aria-hidden="true" focusable="false"><use href="${iconHref(name)}"></use></svg>`;
}

function setIcon(target, name, options = {}) {
  if (!target) return null;
  const label = options.label == null ? '' : String(options.label);
  target.innerHTML = `${iconHtml(name, options.className || '')}${label ? `<span class="xk-action-label">${label}</span>` : ''}`;
  return target;
}

// A moved toolbar can retain an empty external <use> even after the sprite
// has loaded. Retry only missing, visible glyphs with one shared cache key.
export function recoverToolbarIcons(toolbar) {
  window.setTimeout(() => {
    if (!toolbar.isConnected) return;
    for (const use of toolbar.querySelectorAll('.xk-action-icon use')) {
      // Templates and JS can use different versions of the same sprite.
      const match = use.getAttribute('href')?.match(/^\/static\/icons\/operator\.svg\?v=\w+#xk-([a-z0-9-]+)$/);
      if (!match || !KNOWN_ICON_NAMES.has(match[1]) || !use.ownerSVGElement?.getClientRects().length) continue;
      if (use.getBBox().width > 0) continue;
      use.setAttribute('href', `${SPRITE_URL}&retry=1#xk-${match[1]}`);
    }
  }, 350);
}

XKeen.ui.operatorIcons = Object.freeze({
  spriteUrl: SPRITE_URL,
  href: iconHref,
  html: iconHtml,
  set: setIcon,
  names: OPERATOR_ICON_NAMES,
});

export { SPRITE_URL, iconHref, iconHtml, setIcon, OPERATOR_ICON_NAMES };
