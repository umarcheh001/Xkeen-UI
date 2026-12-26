import { test, expect, selectPanelView } from './fixtures.mjs';


const editorContracts = [
  { editor: 'port-proxying-editor', save: 'port-proxying-save-btn', status: 'port-proxying-status' },
  { editor: 'port-exclude-editor', save: 'port-exclude-save-btn', status: 'port-exclude-status' },
  { editor: 'ip-exclude-editor', save: 'ip-exclude-save-btn', status: 'ip-exclude-status' },
  { editor: 'xkeen-config-editor', save: 'xkeen-config-save-btn', status: 'xkeen-config-status' },
];

// Индивидуальные размеры редакторов заменены общей высотой: панель задаёт
// --xk-mini-editor-height: clamp(210px, 27dvh, 290px), а на узком экране —
// clamp(190px, 32dvh, 260px). Отступ до футера ушёл в его собственный padding-top.
const editorBounds = {
  desktop: { min: 210, max: 290 },
  mobile: { min: 190, max: 260 },
};
const footerGutter = 7;


async function mockPorts(page) {
  const payloads = {
    '/api/xkeen/port-proxying': '80\n443\n596:599\n',
    '/api/xkeen/port-exclude': '22\n25\n',
    '/api/xkeen/ip-exclude': '192.168.0.0/16\n2001:db8::/32\n',
    '/api/xkeen/config': '{\n  "xkeen": { "port": "80,443" }\n}\n',
  };

  await page.route('**/api/xkeen/**', async (route) => {
    const url = new URL(route.request().url());
    const content = payloads[url.pathname];
    if (content === undefined) {
      await route.fallback();
      return;
    }
    if (route.request().method() === 'POST') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ ok: true, restarted: false }),
      });
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ok: true, content }),
    });
  });
}


async function openPorts(page, theme, viewport) {
  await page.setViewportSize(viewport);
  await page.addInitScript((nextTheme) => {
    localStorage.setItem('xkeen-theme', nextTheme);
    localStorage.setItem('xkeen.editor.engine', 'codemirror');
  }, theme);
  await mockPorts(page);
  await page.goto('/');
  await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
  await selectPanelView(page, 'xkeen');
  await expect(page.locator('#view-xkeen')).toBeVisible();
  await expect(page.locator('#view-xkeen .xkeen-mini-editor')).toHaveCount(4);
  await expect(page.locator('#view-xkeen .xkeen-mini-editor .xkeen-cm6-host')).toHaveCount(4);
}


async function measurePorts(page) {
  return page.evaluate((contracts) => {
    const items = contracts.map((contract) => {
      const textarea = document.getElementById(contract.editor);
      const card = textarea.closest('.xkeen-mini-editor');
      const editor = card.querySelector('.xkeen-cm6-host, .CodeMirror:not(.xkeen-cm6-host), textarea:not([style*="display: none"])');
      const footer = card.querySelector('.xkeen-mini-footer');
      const status = document.getElementById(contract.status);
      const save = document.getElementById(contract.save);
      const cardRect = card.getBoundingClientRect();
      const editorRect = editor.getBoundingClientRect();
      const footerRect = footer.getBoundingClientRect();
      const statusRect = status.getBoundingClientRect();
      const saveRect = save.getBoundingClientRect();
      return {
        cardHeight: cardRect.height,
        editorHeight: editorRect.height,
        footerDisplay: getComputedStyle(footer).display,
        footerPaddingTop: Number.parseFloat(getComputedStyle(footer).paddingTop),
        footerTop: footerRect.top,
        editorBottom: editorRect.bottom,
        saveTop: saveRect.top,
        statusCenter: statusRect.top + statusRect.height / 2,
        saveCenter: saveRect.top + saveRect.height / 2,
        saveHeight: saveRect.height,
        saveWidth: saveRect.width,
        footerWidth: footerRect.width,
        saveFits: saveRect.left >= footerRect.left && saveRect.right <= footerRect.right + 1 && saveRect.bottom <= cardRect.bottom,
        saveTextFits: save.scrollWidth <= save.clientWidth + 1,
        headerGap: editorRect.top - card.querySelector('.xkeen-mini-head').getBoundingClientRect().bottom,
      };
    });
    return {
      items,
      overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    };
  }, editorContracts);
}


test('panel and standalone mobile ports share the editor footer and fullscreen controls', async ({ page }, testInfo) => {
  await page.addInitScript(() => localStorage.setItem('xkeen-liquid-glass', '1'));
  await openPorts(page, 'dark', { width: 393, height: 720 });
  for (const screen of ['panel', 'standalone']) {
    if (screen === 'standalone') await page.goto('/xkeen');
    const editors = page.locator('.xkeen-files-grid .xkeen-mini-editor');
    await expect(editors.locator('.xkeen-cm6-host')).toHaveCount(4);
    await expect(editors.locator('.xkeen-mini-footer [data-mobile-editor-expand]')).toHaveCount(4);
    await expect(page.locator('#port-proxying-status')).toContainText('загружен');
    const first = editors.first();
    const expand = first.getByRole('button', { name: 'Развернуть редактор' });
    const save = first.locator('#port-proxying-save-btn');
    await expect(expand).toBeVisible();
    await expect(save).toHaveText('Сохранить');
    await page.screenshot({ path: testInfo.outputPath(`ports-${screen}.png`), animations: 'disabled' });
    for (const width of [393, 320]) {
      await page.setViewportSize({ width, height: 720 });
      expect(await first.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
      expect(await save.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
      expect((await expand.boundingBox()).y).toBeCloseTo((await save.boundingBox()).y, 0);
    }
    await expand.click();
    await expect(page.locator('#xk-mobile-editor-dialog .xkeen-cm6-host')).toBeVisible();
    await page.getByRole('button', { name: 'Выйти из полного экрана' }).click();
    await expect(first.locator('.xkeen-cm6-host')).toBeVisible();
    await save.click();
    await expect(page.locator('#port-proxying-status')).toContainText('сохранён.');
    await page.setViewportSize({ width: 393, height: 720 });
  }
});

test('large port descriptions fit above their editors', async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('xkeen-layout-v1', JSON.stringify({ cardDescScale: 1.4 }));
  });
  await openPorts(page, 'light', { width: 1440, height: 900 });
  for (const width of [1440, 1024]) {
    await page.setViewportSize({ width, height: 900 });
    for (const card of await page.locator('#view-xkeen .xkeen-mini-editor').all()) {
      const description = card.locator('.xk-card-desc');
      const text = await description.boundingBox();
      const editor = await card.locator('.xkeen-cm6-host').boundingBox();
      const footer = await card.locator('.xkeen-mini-footer').boundingBox();
      expect(text.y + text.height).toBeLessThanOrEqual(editor.y + 1);
      expect(footer.y - (editor.y + editor.height)).toBeLessThanOrEqual(1);
      expect(await description.evaluate(el => el.scrollHeight - el.clientHeight)).toBeLessThanOrEqual(1);
    }
  }
});

test('standalone save indicator stays inside the phone header', async ({ page }) => {
  await mockPorts(page);
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  await page.route('**/api/xkeen/port-proxying*', async route => {
    if (route.request().method() === 'POST') await pending;
    await route.fallback();
  });
  await page.setViewportSize({ width: 360, height: 800 });
  await page.goto('/xkeen');
  await expect(page.locator('#port-proxying-status')).toContainText('загружен');
  try {
    await page.locator('#port-proxying-save-btn').click();
    const activity = page.locator('.xk-global-header-activity.is-active');
    await expect(activity).toBeVisible();
    await expect(activity).toHaveCSS('width', '36px');
    await expect(activity).toHaveCSS('height', '36px');
    for (const width of [320, 360, 393, 430]) {
      await page.setViewportSize({ width, height: 800 });
      const header = await page.locator('.xk-page-header').boundingBox();
      const indicator = await activity.boundingBox();
      expect(indicator.x).toBeGreaterThanOrEqual(header.x);
      expect(indicator.x + indicator.width).toBeLessThanOrEqual(header.x + header.width);
      expect(indicator.y + indicator.height).toBeLessThanOrEqual(header.y + header.height);
    }
  } finally {
    release();
  }
});

test.describe('Operator Console Stage 4 ports', () => {
  for (const theme of ['dark', 'light']) {
    test(`bounded editors and compact footers in ${theme}`, async ({ page }) => {
      await openPorts(page, theme, { width: 1440, height: 900 });
      const layout = await measurePorts(page);

      expect(layout.overflow).toBeLessThanOrEqual(1);
      for (const item of layout.items) {
        expect(item.editorHeight).toBeGreaterThanOrEqual(editorBounds.desktop.min - 1);
        expect(item.editorHeight).toBeLessThanOrEqual(editorBounds.desktop.max + 1);
        expect(item.footerDisplay).toBe('flex');
        expect(item.footerTop).toBeGreaterThanOrEqual(item.editorBottom - 1);
        expect(item.footerPaddingTop).toBeGreaterThanOrEqual(footerGutter);
        expect(item.saveTop).toBeGreaterThanOrEqual(item.editorBottom + footerGutter);
        expect(Math.abs(item.statusCenter - item.saveCenter)).toBeLessThanOrEqual(1);
        expect(item.saveHeight).toBeLessThanOrEqual(32.5);
        expect(item.saveWidth).toBeLessThan(item.footerWidth * 0.4);
      }

      // Двухколоночная сетка растягивает карточки: все четыре одной высоты.
      expect(layout.items[0].cardHeight).toBeLessThanOrEqual(430);
      for (const item of layout.items) {
        expect(Math.abs(item.cardHeight - layout.items[0].cardHeight)).toBeLessThanOrEqual(1);
        expect(Math.abs(item.editorHeight - layout.items[0].editorHeight)).toBeLessThanOrEqual(1);
      }

      await page.locator('#port-proxying-save-btn').click();
      await expect(page.locator('#port-proxying-status')).toHaveText('port_proxying.lst сохранён.');
      await expect(page.locator('#port-proxying-save-btn')).toHaveAccessibleName(/Сохранить port_proxying\.lst/);
    });
  }

  test.describe('phone', () => {
    test.use({ isMobile: true, hasTouch: true, deviceScaleFactor: 1 });
    for (const theme of ['dark', 'light']) {
      test(`bounded editors keep all four save buttons reachable in ${theme}`, async ({ page }, testInfo) => {
        test.setTimeout(90_000);
        await openPorts(page, theme, { width: 393, height: 850 });
        for (const size of [{ width: 320, height: 580 }, { width: 393, height: 850 }, { width: 900, height: 360 }]) {
          await page.setViewportSize(size);
          const layout = await measurePorts(page);
          expect(layout.overflow).toBeLessThanOrEqual(1);
          for (const item of layout.items) {
            expect(item.editorHeight).toBeGreaterThanOrEqual(editorBounds.mobile.min - 1);
            expect(item.editorHeight).toBeLessThanOrEqual(editorBounds.mobile.max + 1);
            expect(item.footerDisplay).toBe('grid');
            expect(item.headerGap).toBeLessThanOrEqual(8);
            expect(item.footerTop).toBeGreaterThanOrEqual(item.editorBottom - 1);
            expect(item.saveTop).toBeGreaterThanOrEqual(item.editorBottom + footerGutter);
            expect(item.saveHeight).toBe(32);
            expect(item.saveFits && item.saveTextFits, JSON.stringify(item)).toBe(true);
          }
          for (const contract of editorContracts) {
            const response = page.waitForResponse(r => r.url().includes('/api/xkeen/') && r.request().method() === 'POST');
            await page.locator(`#${contract.save}`).click();
            expect((await (await response).json()).ok).toBe(true);
            await expect(page.locator(`#${contract.status}`)).toContainText('сохранён.');
          }
          if (size.width === 393) {
            const first = page.locator('#view-xkeen .xkeen-mini-editor').first();
            await first.scrollIntoViewIfNeeded();
            await first.screenshot({ path: testInfo.outputPath(`ports-${theme}.png`) });
          }
        }
      });
    }
  });
});
