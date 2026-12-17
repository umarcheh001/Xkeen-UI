export function initPanelHolidayBrand() {
  const title = document.querySelector('#xk-brand-title');
  if (!title) return;

  const brand = title.parentElement;
  const header = brand.closest('.panel-header');
  const neighbours = header.querySelectorAll('.xk-resource-monitor, .header-right');
  const decoration = document.createElement('span');
  decoration.className = 'xk-holiday-brand';
  decoration.setAttribute('aria-hidden', 'true');
  const parts = {
    left: new URL('../../icons/holiday-brand-left.png', import.meta.url),
    right: new URL('../../icons/holiday-brand-right.png', import.meta.url),
    tree: new URL('../../icons/holiday-brand-tree.png', import.meta.url),
    snowman: new URL('../../icons/holiday-brand-snowman.png', import.meta.url),
  };

  function positionDecoration() {
    const box = title.getBoundingClientRect();
    const anchor = brand.getBoundingClientRect();
    const clipped = title.scrollWidth > title.clientWidth + 1;
    const nextLeft = Math.min(...Array.from(neighbours, element => {
      const neighbour = element.getBoundingClientRect();
      return neighbour.width && neighbour.left >= box.left ? neighbour.left : Infinity;
    }));
    const room = nextLeft - box.right;
    decoration.style.left = `${box.left - anchor.left}px`;
    decoration.style.top = `${box.top - anchor.top}px`;
    decoration.style.width = `${box.width}px`;
    decoration.style.height = `${box.height}px`;
    // Leave 2 px between the tree's outer edge and the next header item.
    decoration.dataset.tree = String(!clipped && room >= 34);
    decoration.dataset.flakes = String(!clipped && room >= 10 && box.width >= 28);
  }

  const resize = new ResizeObserver(positionDecoration);
  const rename = new MutationObserver(positionDecoration);

  function updateSeason() {
    const now = new Date();
    const month = now.getMonth();
    const day = now.getDate();
    const festive = (month === 11 && day >= 24) || (month === 0 && day <= 10);
    if (festive && !decoration.isConnected) {
      if (!decoration.childElementCount) {
        for (const [part, url] of Object.entries(parts)) {
          const image = document.createElement('img');
          image.alt = '';
          image.dataset.part = part;
          image.src = url.href;
          decoration.append(image);
        }
      }
      brand.append(decoration);
      for (const element of [header, brand, title, ...neighbours]) resize.observe(element);
      rename.observe(title, { childList: true, characterData: true, subtree: true });
      positionDecoration();
    } else if (!festive && decoration.isConnected) {
      resize.disconnect();
      rename.disconnect();
      decoration.remove();
    }
    const tomorrow = new Date(now.getFullYear(), month, day + 1);
    window.setTimeout(updateSeason, tomorrow - now);
  }

  updateSeason();
}
