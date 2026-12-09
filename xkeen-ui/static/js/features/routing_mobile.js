import { animateScreenEnter, syncTabIndicator } from 'xk-core/js/pages/screen_motion.js';

const PHONE_LAYOUT = '(max-width: 720px), (max-height: 520px) and (pointer: coarse)';
const ALWAYS_OPEN_PANES = new Set(['outbounds', 'inbounds', 'dat', 'backups']);

export function initRoutingMobile() {
  const view = document.getElementById('view-routing');
  const nav = view?.querySelector('.xk-routing-mobile-nav');
  if (!nav || nav.dataset.wired) return;
  nav.dataset.wired = '1';
  const media = window.matchMedia(PHONE_LAYOUT);
  const buttons = [...nav.querySelectorAll('[data-routing-mobile-tab]')];
  const cards = [...view.querySelectorAll('[data-routing-pane]')];
  let selected = 'config';

  function select(pane, open = false, scroll = false) {
    if (!media.matches) return;
    const button = buttons.find(item => item.dataset.routingMobileTab === pane && !item.hidden);
    if (!button) return;
    const direction = buttons.indexOf(button) - buttons.findIndex(item => item.dataset.routingMobileTab === selected);
    selected = pane;
    view.classList.add('xk-routing-mobile-ready');
    view.dataset.routingMobilePane = pane;
    cards.forEach(card => card.classList.toggle('is-mobile-pane-active', card.dataset.routingPane === pane));
    buttons.forEach(item => item.setAttribute('aria-pressed', String(item === button)));
    syncTabIndicator(nav);
    const header = document.getElementById(button.dataset.routingMobileHeader);
    const body = header?.nextElementSibling;
    if ((open || ALWAYS_OPEN_PANES.has(pane)) && body?.style.display === 'none') header.click();
    if (scroll) {
      view.scrollTop = 0;
      window.scrollTo({ top: 0, behavior: 'instant' });
    }
    if (direction) cards.filter(card => card.dataset.routingPane === pane).forEach(card => animateScreenEnter(card, direction));
    requestAnimationFrame(() => window.dispatchEvent(new Event('resize')));
  }

  function sync() {
    buttons.forEach(button => {
      const header = document.getElementById(button.dataset.routingMobileHeader);
      button.hidden = !header || header.closest('.card')?.style.display === 'none';
      if (!header) return;
      button.setAttribute('aria-controls', header.nextElementSibling?.id || header.id);
      if (ALWAYS_OPEN_PANES.has(button.dataset.routingMobileTab)) {
        header.toggleAttribute('data-routing-mobile-static-header', media.matches);
        if (media.matches) {
          header.removeAttribute('role');
          header.removeAttribute('tabindex');
        } else {
          header.setAttribute('role', 'button');
          header.setAttribute('tabindex', '0');
        }
      }
    });
    nav.style.setProperty('--xk-routing-tabs', buttons.filter(button => !button.hidden).length);
    if (buttons.find(button => button.dataset.routingMobileTab === selected)?.hidden) selected = 'config';
    select(selected);
  }

  nav.addEventListener('click', event => {
    const button = event.target.closest('[data-routing-mobile-tab]');
    if (button) select(button.dataset.routingMobileTab, true, true);
  });
  function keepMobileCardOpen(event) {
    if (!media.matches) return;
    const header = event.target.closest?.('[data-routing-mobile-static-header]');
    if (!header) return;
    if (event.type === 'keydown' && event.key !== 'Enter' && event.key !== ' ') return;
    // Opening from the tab bar also loads the card's content through its existing handlers.
    if (event.type === 'click' && !event.isTrusted && header.nextElementSibling?.style.display === 'none') return;
    event.preventDefault();
    event.stopPropagation();
  }
  // Capture before the lazy card handlers on document.
  window.addEventListener('click', keepMobileCardOpen, true);
  window.addEventListener('keydown', keepMobileCardOpen, true);
  // Existing shortcuts can open another card without using the mobile bar.
  view.addEventListener('click', event => {
    const header = event.target.closest('.commands-header');
    const card = header?.closest('[data-routing-pane]');
    if (card && card.dataset.routingPane !== selected) select(card.dataset.routingPane);
  }, true);
  document.addEventListener('xkeen:routing-reveal', event => select(event.detail?.pane));
  document.addEventListener('xkeen:ui-settings-changed', sync);
  window.addEventListener('xkeen-routing-mode', sync);
  media.addEventListener('change', sync);
  sync();
}
