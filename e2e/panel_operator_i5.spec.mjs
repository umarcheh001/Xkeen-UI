import { test, expect, selectPanelView } from './fixtures.mjs';

const TOP_LEVEL_VIEWS = ['routing', 'xkeen', 'commands', 'files'];

// Части экрана, которые зависят от машины и момента запуска, а не от вёрстки:
// отметка времени последней проверки ядер и всё, что файловый менеджер читает
// с реальной файловой системы (листинги, пути, свободное место, статус lftp).
// Без масок эталон закреплял бы состояние конкретного компьютера.
const SNAPSHOT_MASKS = {
  commands: ['#cores-checked-at'],
  files: ['.fm-list', '.fm-path-input', '#fm-footer-status', '#fm-disabled-note'],
};
// The operations journal on five screens reads the shared restart.log of the
// test server, which other specs write to: its counts, summary and rows differ
// from run to run, the frame around them does not.
const JOURNAL_MASKS = ['.xk-jr-seg', '.xk-jr-sum', '.xk-jr-box'];

// Маска рисуется по фактическому боксу элемента, поэтому строка «проверено: HH:MM»
// (она же «проверяем...», «проверка не выполнена» или пустая) меняла ширину маски
// от прогона к прогону и открывала соседние пиксели. Фиксируем геометрию, чтобы
// маска всегда закрывала один и тот же прямоугольник. Высота тоже задана: у пустой
// строки она нулевая, и маска не рисовалась вовсе.
const STABLE_MASK_GEOMETRY = `
  #cores-checked-at {
    display: inline-block !important;
    width: 190px !important;
    min-height: 16px !important;
    overflow: hidden !important;
    white-space: nowrap !important;
  }
  .xk-jr-seg {
    width: 150px !important;
  }
  .xk-jr-sum {
    display: flex !important;
    height: 18px !important;
    overflow: hidden !important;
  }
  .xk-jr-box {
    height: 200px !important;
    max-height: none !important;
  }
`;

async function openPanel(page, theme, viewport = { width: 1440, height: 900 }) {
  await page.setViewportSize(viewport);
  await page.addInitScript((nextTheme) => {
    localStorage.setItem('xkeen-theme', nextTheme);
    localStorage.setItem('xkeen.editor.engine', 'codemirror');
  }, theme);
  await page.goto('/');
  await expect(page.locator('body')).toHaveClass(/\bpanel-page\b/);
  await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
  await expect(page.locator('#xk-top-level-screen-mount [data-xk-top-level-screen-root]').first()).toBeAttached();
  await expect(page.locator('.xk-header-sections-trigger')).toBeVisible();
  await page.evaluate(() => document.fonts?.ready);
}

async function freezeAnimations(page) {
  await page.addStyleTag({
    content: `*, *::before, *::after { animation: none !important; transition: none !important; caret-color: transparent !important; }`,
  });
  await page.addStyleTag({ content: STABLE_MASK_GEOMETRY });
}

async function expectNoOverflow(page) {
  const width = await page.evaluate(() => Math.max(document.body.scrollWidth, document.documentElement.scrollWidth));
  expect(width).toBeLessThanOrEqual(await page.evaluate(() => window.innerWidth) + 1);
}

test.describe('Operator Console I5 accessibility and responsive contract', () => {
  for (const theme of ['dark', 'light']) {
    test(`operator icons keep monochrome state contract in ${theme}`, async ({ page }) => {
      await openPanel(page, theme);
      const result = await page.locator('.xk-action-icon').evaluateAll((nodes) => {
        const node = nodes.find((candidate) => candidate.getBoundingClientRect().width > 0) || nodes[0];
        const style = getComputedStyle(node);
        const use = node.querySelector('use');
        return {
          width: node.getBoundingClientRect().width,
          height: node.getBoundingClientRect().height,
          fill: style.fill,
          stroke: style.stroke,
          strokeWidth: style.strokeWidth,
          href: use?.getAttribute('href') || '',
        };
      });
      expect(result.width).toBeGreaterThanOrEqual(15);
      expect(result.width).toBeLessThanOrEqual(22);
      expect(result.height).toBeGreaterThanOrEqual(15);
      expect(result.height).toBeLessThanOrEqual(22);
      expect(result.fill).toBe('none');
      expect(result.stroke).not.toBe('none');
      expect(Number.parseFloat(result.strokeWidth)).toBeCloseTo(1.75, 2);
      expect(result.href).toMatch(/^\/static\/icons\/operator\.svg(?:\?[^#]+)?#xk-/);

      const unnamed = await page.locator('button:visible, [role="button"]:visible, a[href]:visible, summary:visible').evaluateAll((nodes) => nodes
        .filter((node) => node.querySelector('.xk-action-icon'))
        .filter((node) => !((node.getAttribute('aria-label') || node.getAttribute('title') || node.getAttribute('data-tooltip') || node.textContent || '').trim()))
        .map((node) => node.id || node.className));
      expect(unnamed).toEqual([]);
    });

    test(`keyboard focus, hover tooltip and zoom remain usable in ${theme}`, async ({ page }) => {
      await openPanel(page, theme);
      // Service buttons carry icons too but wait in the closed service menu.
      const iconButton = page.locator('button:has(.xk-action-icon)[aria-label]:visible, button:has(.xk-action-icon)[data-tooltip]:visible').first();
      await expect(iconButton).toBeVisible();
      await iconButton.focus();
      const focus = await iconButton.evaluate((node) => {
        const style = getComputedStyle(node);
        return { outlineWidth: style.outlineWidth, outlineStyle: style.outlineStyle };
      });
      expect(focus.outlineStyle).toBe('solid');
      expect(Number.parseFloat(focus.outlineWidth)).toBeGreaterThanOrEqual(2);

      await page.evaluate(() => { document.documentElement.style.zoom = '1.25'; });
      await expectNoOverflow(page);
      await page.evaluate(() => { document.documentElement.style.zoom = '1.5'; });
      await expectNoOverflow(page);
    });
  }

  test('forced-colors keeps operator SVG and visible focus usable', async ({ page }) => {
    await page.emulateMedia({ forcedColors: 'active' });
    await openPanel(page, 'dark');
    const icon = page.locator('.xk-action-icon:visible').first();
    await expect(icon).toBeVisible();
    // Chromium maps SVG paint values to system colors in forced-colors mode,
    // so computed fill/stroke is not a stable contract. Visibility and the
    // focus assertion below verify the user-perceived accessible fallback.
    const focusable = page.locator('button, [role="button"], a[href], summary').first();
    await focusable.focus();
    // The ring comes from our own forced-colors block, not from whatever the
    // browser happens to draw by default: that default changed once already
    // and took the assertion with it.
    await expect(focusable).toHaveCSS('outline-style', 'solid');
    const width = await focusable.evaluate((node) => Number.parseFloat(getComputedStyle(node).outlineWidth));
    expect(width).toBeGreaterThanOrEqual(2);
  });

  test('mobile controls keep the compact 32px target without glyph scaling or page overflow', async ({ page }) => {
    await openPanel(page, 'dark', { width: 390, height: 844 });
    // The mobile Xray workspace deliberately switches to compact 32px controls
    // (see editor_mobile_toolbar.spec.mjs and mobile_selects.spec.mjs).
    const geometry = await page.locator('#routing-save-btn').evaluate((node) => ({
      control: Math.min(node.getBoundingClientRect().width, node.getBoundingClientRect().height),
      glyph: node.querySelector('.xk-action-icon')?.getBoundingClientRect().width || 0,
    }));
    expect(geometry.control).toBeGreaterThanOrEqual(32);
    expect(geometry.glyph).toBeGreaterThanOrEqual(15);
    expect(geometry.glyph).toBeLessThanOrEqual(22);
    await expectNoOverflow(page);
  });

  test('visual regression snapshots cover representative views and editor modal', async ({ page }) => {
    // Snapshot must not depend on whether the local test host has XKeen installed.
    await page.route('**/api/xkeen/command-capabilities', route => route.fulfill({
      contentType: 'application/json',
      body: JSON.stringify({ known: false, flags: [] }),
    }));
    // Полоса ядер на вкладке «Команды» зависит от машины: какие ядра найдены
    // и ответил ли GitHub. Эталон снимается с заданного ответа, а не с сети.
    await page.route('**/api/cores/versions', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          ok: true,
          cores: {
            xray: { installed: true, version: '26.6.1' },
            mihomo: { installed: true, version: '1.19.30' },
          },
        }),
      });
    });
    await page.route('**/api/cores/updates*', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          ok: true,
          refreshing: false,
          stale: false,
          latest: {
            xray: { ok: true, stable: { tag: 'v26.6.1', url: 'https://example.test/xray' } },
            mihomo: { ok: true, stable: { tag: 'v1.19.30', url: 'https://example.test/mihomo' } },
          },
          installed: {
            xray: { installed: true, version: '26.6.1' },
            mihomo: { installed: true, version: '1.19.30' },
          },
          update_available: { xray: false, mihomo: false },
          prerelease_update_available: { xray: false, mihomo: false },
        }),
      });
    });
    await openPanel(page, 'dark');
    await freezeAnimations(page);
    // Эталоны снимают саму вкладку, а закреплённая шапка при снимке элемента наезжает на её верх.
    await page.evaluate(() => document.body.classList.remove('xk-header-sticky'));
    for (const view of TOP_LEVEL_VIEWS) {
      await selectPanelView(page, view);
      await expect(page.locator(`#view-${view}`)).toBeVisible();
      if (view === 'commands') {
        // Полоса ядер заполняется после ответа сервера: снимаем уже заполненную.
        await expect(page.locator('#core-xray-stable-release')).toBeVisible();
        await expect(page.locator('#core-mihomo-stable-release')).toBeVisible();
      }
      if (view === 'files') {
        // Код вкладки подгружается по нажатию. Без этого ожидания незапустившийся
        // файловый менеджер выглядел как расхождение эталона на 16 тысяч точек.
        await expect(page.locator('#view-files .fm-bookmarks-control').first()).toBeVisible();
      }
      await expect(page.locator(`#view-${view}`)).toHaveScreenshot(`i5-${view}-dark-desktop.png`, {
        animations: 'disabled',
        caret: 'hide',
        maxDiffPixels: 300,
        mask: [...(SNAPSHOT_MASKS[view] || []), ...JOURNAL_MASKS].map((selector) => page.locator(`#view-${view} ${selector}`)),
      });
    }

    await selectPanelView(page, 'routing');
    const outboundsBody = page.locator('#outbounds-body');
    if (!(await outboundsBody.isVisible())) await page.locator('#outbounds-header').click();
    await page.locator('#outbounds-open-editor-btn').click();
    await expect(page.locator('#json-editor-modal')).toBeVisible();
    await expect(page.locator('#json-editor-modal .modal-content')).toHaveScreenshot('i5-editor-workbench-dark-desktop.png', {
      animations: 'disabled',
      caret: 'hide',
      maxDiffPixels: 180,
    });
  });
});
