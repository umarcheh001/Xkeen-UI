import { devices } from '@playwright/test';
import { test, expect, settleAnimations } from './fixtures.mjs';

test.use({ ...devices['Pixel 7'], viewport: { width: 393, height: 850 }, deviceScaleFactor: 1, locale: 'ru-RU' });

async function openSettings(page) {
  await page.route('**/api/capabilities', route => route.fulfill({ json: {
    websocket: false, terminal: { pty: false },
    moduleRegistry: { effective_module_ids: ['core', 'tool.editor', 'engine.xray', 'engine.mihomo'] },
    editor: { variant: 'full', capabilities: ['codemirror', 'monaco', 'diff'] }, modules: {},
  } }));
  await page.goto('/');
  await page.locator('[aria-controls="xk-mihomo-panel-menu"]').click();
  await page.locator('#ui-settings-open-btn').click();
  await expect(page.locator('#ui-settings-status')).toHaveText('Готово.');
}

for (const theme of ['dark', 'light']) {
  test(`mobile UI settings show one section with reachable navigation in ${theme}`, async ({ page }, testInfo) => {
    test.setTimeout(90_000);
    await openSettings(page);
    await page.evaluate(theme => window.XKeen.ui.applyTheme(theme), theme);
    const modal = page.locator('#ui-settings-modal');
    const picker = modal.locator('#ui-settings-section-picker');
    const keys = await picker.locator('option').evaluateAll(options => options.map(option => option.value));
    expect(keys).toContain('scrolling');
    expect(keys).toContain('resources');
    expect(keys).toEqual(['scrolling', 'editor', 'resources', 'logs', 'routing', 'mihomo', 'auth']);
    await expect(modal.locator('#ui-settings-close-btn')).toBeFocused();
    for (const viewport of [{ width: 320, height: 580 }, { width: 393, height: 850 }, { width: 900, height: 360 }]) {
      await page.setViewportSize(viewport);
      await settleAnimations(modal);
      await expect(modal.locator('#ui-settings-nav')).toBeHidden();
      for (const key of keys) {
        await picker.selectOption(key);
        await expect(modal.locator('.xk-ui-settings-section:visible')).toHaveCount(1);
        await expect(modal.locator(`#ui-settings-section-${key}`)).toBeVisible();
        const layout = await modal.evaluate(el => {
          const rect = selector => el.querySelector(selector).getBoundingClientRect().toJSON();
          const selectors = ['.modal-content', '.modal-body', '.xk-ui-settings-mobile-nav', '.xk-ui-settings-shell', '.xk-ui-settings-sections', '.xk-ui-settings-section', '.xk-ui-settings-item', '.xk-ui-settings-item-copy', '.xk-ui-settings-input', '.xk-ui-settings-select', '.xk-ui-settings-actions'];
          return { frame: rect('.modal-content'), header: rect('.modal-header'), picker: rect('#ui-settings-section-picker'),
            content: rect('.xk-ui-settings-sections'), close: rect('.modal-close'), scrollTop: el.querySelector('.xk-ui-settings-sections').scrollTop,
            overflowing: selectors.filter(selector => [...el.querySelectorAll(selector)].some(node => node.clientWidth && node.scrollWidth > node.clientWidth + 1)),
          };
        });
        expect(layout.overflowing).toEqual([]);
        expect(layout.frame.y).toBeGreaterThanOrEqual(0);
        expect(layout.frame.bottom).toBeLessThanOrEqual(viewport.height + 1);
        expect(layout.picker.top).toBeGreaterThanOrEqual(layout.header.bottom);
        expect(layout.picker.height).toBeGreaterThanOrEqual(40);
        expect(layout.picker.bottom).toBeLessThanOrEqual(layout.content.top + 1);
        expect(layout.close.bottom).toBeLessThanOrEqual(viewport.height);
        expect(layout.content.height).toBeGreaterThan(100);
        expect(layout.scrollTop).toBe(0);
        if (viewport.width === 393 && ['editor', 'scrolling', 'resources'].includes(key)) {
          await modal.screenshot({ path: testInfo.outputPath(`settings-${key}-${theme}.png`) });
        }
        await modal.locator('.xk-ui-settings-sections').evaluate(el => { el.scrollTop = el.scrollHeight; });
        await expect(picker).toHaveValue(key);
        await expect(modal.locator(`#ui-settings-nav-btn-${key}`)).toHaveAttribute('aria-current', 'true');
      }
    }
    await picker.selectOption('editor');
    await page.setViewportSize({ width: 1440, height: 960 });
    await expect(picker).toBeHidden();
    await expect(modal.locator('#ui-settings-nav')).toBeVisible();
    await expect(modal.locator('.xk-ui-settings-section:visible')).toHaveCount(keys.length);
    await page.setViewportSize({ width: 393, height: 850 });
    await expect(modal.locator('.xk-ui-settings-section:visible')).toHaveCount(1);
    await modal.locator('#ui-settings-close-btn').click();
    await expect(modal).toBeHidden();
  });
}

test('mobile settings save values and keep controls visible above the keyboard', async ({ page }) => {
  await openSettings(page);
  const modal = page.locator('#ui-settings-modal');
  const picker = modal.locator('#ui-settings-section-picker');
  await picker.selectOption('resources');
  const budget = modal.locator('[data-ui-settings-control="runtime-memory-budget"]');
  await budget.selectOption('128');
  await expect(modal.locator('#ui-settings-status')).toHaveText('Сохранено.');
  await modal.locator('#ui-settings-close-btn').click();
  await page.locator('[aria-controls="xk-mihomo-panel-menu"]').click();
  await page.locator('#ui-settings-open-btn').click();
  await expect(budget).toHaveValue('128');
  await picker.selectOption('editor');
  await modal.locator('[data-ui-settings-control="editor-codemirror-font-scale"]').focus();
  await page.evaluate(() => {
    Object.defineProperty(window.visualViewport, 'height', { configurable: true, value: 400 });
    Object.defineProperty(window.visualViewport, 'offsetTop', { configurable: true, value: 65 });
    window.visualViewport.dispatchEvent(new Event('resize'));
  });
  await settleAnimations(modal);
  const frame = await modal.locator('.modal-content').boundingBox();
  expect(frame.y).toBeCloseTo(65, 0);
  expect(frame.height).toBeCloseTo(400, 0);
  const close = await modal.locator('.modal-close').boundingBox();
  expect(close.y).toBeGreaterThanOrEqual(65);
  expect(close.y + close.height).toBeLessThanOrEqual(465);
  await picker.selectOption('scrolling');
  await expect(modal.locator('#ui-settings-section-scrolling')).toBeVisible();
  await modal.locator('#ui-settings-close-btn').click();
  await expect(modal).toBeHidden();
});
